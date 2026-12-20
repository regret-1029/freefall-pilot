"""Unified multi-agent router and authoritative global Emergency Stop coordinator."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..brain_client import BrainSupervisor, EventBus
from ..config import PilotConfig
from ..ledger import Ledger
from ..power import PowerKeepAwake
from ..stop_gate import ControlLockedError, StopGate
from ..wake import WakeManager
from .antigravity import AntigravityAdapterMixin
from .codex import CodexAdapterMixin
from .gui_relay import GuiRelayAdapterMixin

logger = logging.getLogger("pilot.agents")


class AgentRouter(CodexAdapterMixin, AntigravityAdapterMixin, GuiRelayAdapterMixin):
    """Unified multi-brain orchestrator for mobile takeover.

    Supports:
      - `codex`       : Native Codex CLI (uses logged-in ChatGPT plan, zero API key, --json streaming, -i screenshot, resume)
      - `antigravity` : Native Antigravity ConversationService / agy CLI when configured, else foreground-verified safe relay
      - `dsh`         : DeepSeek Harness Desktop (Wake + Foreground-Verified Safe Relay)
      - `workbuddy`   : WorkBuddy Desktop (Wake + Foreground-Verified Safe Relay)
      - `doubao`      : 豆包 Desktop (Wake + Foreground-Verified Safe Relay)
      - `freefall`    : Freefall Owner Brain WebSocket (GUI clicks/keys + real confirm.request approval)
    """

    def __init__(
        self,
        cfg: PilotConfig,
        ledger: Ledger,
        bus: EventBus,
        brain: BrainSupervisor,
        wake: WakeManager,
        power: PowerKeepAwake,
        notify_callback: Callable[[str, str, dict[str, Any]], Awaitable[None]] | None = None,
        stop_gate: StopGate | None = None,
    ) -> None:
        self.cfg = cfg
        self.ledger = ledger
        self.bus = bus
        self.brain = brain
        self.wake = wake
        self.power = power
        self.notify_callback = notify_callback
        self.stop_gate = stop_gate or brain.stop_gate
        self._running_procs: dict[int, asyncio.subprocess.Process] = {}
        self._running_tasks: dict[int, asyncio.Task[Any]] = {}
        self._spawning_tasks: set[int] = set()
        self._request_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self.codex_sandbox: str = cfg.codex_sandbox if cfg.codex_sandbox in ("read-only", "workspace-write") else "workspace-write"

    async def shutdown(self) -> None:
        """Cancel background agent polling/runner tasks cleanly before closing SQLite."""
        tasks = list(self._running_tasks.values())
        self._running_tasks.clear()
        for t in tasks:
            if not t.done():
                t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # -- Discovery & Status -------------------------------------------------

    def list_agents(self, wake_apps: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        pkg = sys.modules["pilot.agents"]
        codex_bin = pkg.discover_codex_bin(self.cfg.codex_bin)
        agy_mode, _agy_info = self._antigravity_transport()
        w_list = wake_apps if wake_apps is not None else self.wake.list_apps()
        wake_map = {w["app_id"]: w for w in w_list}

        return [
            {
                "id": "codex",
                "name": "GPT（ChatGPT 订阅）",
                "short_name": "GPT",
                "role_desc": "聪明全能 · 可看电脑截图写代码、查文件、多轮追问",
                "transport": "cli_stream",
                "available": codex_bin is not None,
                "supports_screenshot": True,
                "supports_resume": True,
                "sandbox": self.codex_sandbox,
                "detail": "直连对话（免 API 费）" if codex_bin else "未找到 codex.exe",
            },
            {
                "id": "antigravity",
                "name": "Antigravity（超级助手）",
                "short_name": "Antigravity",
                "role_desc": "直接调度电脑工具、文件与桌面操作",
                "transport": agy_mode,
                "available": True,
                "running": bool((wake_map.get("antigravity") or {}).get("running")),
                "supports_screenshot": False,
                "supports_resume": False,
                "detail": "原生直连" if agy_mode in ("conversation_api", "agy_cli") else "安全核验窗口发送",
            },
            {
                "id": "dsh",
                "name": "DeepSeek（DSH 桌面）",
                "short_name": "DeepSeek",
                "role_desc": "深度思考 · 自动打开并核对窗口后安全发送",
                "transport": "window_relay",
                "available": bool((wake_map.get("dsh") or {}).get("installed")),
                "running": bool((wake_map.get("dsh") or {}).get("running")),
                "supports_screenshot": False,
                "supports_resume": False,
                "detail": "安全核验窗口发送",
            },
            {
                "id": "workbuddy",
                "name": "WorkBuddy（办公搭子）",
                "short_name": "WorkBuddy",
                "role_desc": "办公文档与任务 · 自动打开并核对窗口后安全发送",
                "transport": "window_relay",
                "available": bool((wake_map.get("workbuddy") or {}).get("installed")),
                "running": bool((wake_map.get("workbuddy") or {}).get("running")),
                "supports_screenshot": False,
                "supports_resume": False,
                "detail": "安全核验窗口发送",
            },
            {
                "id": "doubao",
                "name": "豆包（日常助手）",
                "short_name": "豆包",
                "role_desc": "轻松问答与写作 · 自动打开并核对窗口后安全发送",
                "transport": "window_relay",
                "available": bool((wake_map.get("doubao") or {}).get("installed")),
                "running": bool((wake_map.get("doubao") or {}).get("running")),
                "supports_screenshot": False,
                "supports_resume": False,
                "detail": "安全核验窗口发送",
            },
            {
                "id": "freefall",
                "name": "Freefall（看屏点鼠标）",
                "short_name": "Freefall 控屏",
                "role_desc": "直接看屏点鼠标打字 · 危险点击先在手机问你",
                "transport": "ws_owner",
                "available": self.brain.connected,
                "mode": self.brain.mode,
                "provider": self.brain.provider,
                "supports_screenshot": True,
                "supports_resume": False,
                "detail": f"模型：{self.brain.provider or '未连接'}（本地 4B 较慢，建议优先用 GPT/Antigravity）",
            },
        ]

    # -- Dispatch -----------------------------------------------------------

    async def submit(
        self,
        agent: str,
        text: str,
        *,
        mode: str | None = None,
        provider: str | None = None,
        attach_screenshot: bool = False,
        attachment_jpeg: bytes | None = None,
        auto_send: bool = True,
        parent_local_id: int | None = None,
        resume_session_id: str | None = None,
        parent_mode: str | None = None,
        actor: str = "mobile",
        source_ip: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("任务内容不能为空")

        if request_id:
            req_key = (actor, request_id.strip())
            lock = self._request_locks.setdefault(req_key, asyncio.Lock())
            async with lock:
                try:
                    existing = self.ledger.find_by_request_id(actor, request_id)
                    if existing is not None:
                        return existing
                    return await self._submit_unlocked(
                        agent,
                        cleaned,
                        mode=mode,
                        provider=provider,
                        attach_screenshot=attach_screenshot,
                        attachment_jpeg=attachment_jpeg,
                        auto_send=auto_send,
                        parent_local_id=parent_local_id,
                        resume_session_id=resume_session_id,
                        parent_mode=parent_mode,
                        actor=actor,
                        source_ip=source_ip,
                        request_id=request_id,
                    )
                finally:
                    if not lock.locked():
                        self._request_locks.pop(req_key, None)

        return await self._submit_unlocked(
            agent,
            cleaned,
            mode=mode,
            provider=provider,
            attach_screenshot=attach_screenshot,
            attachment_jpeg=attachment_jpeg,
            auto_send=auto_send,
            parent_local_id=parent_local_id,
            resume_session_id=resume_session_id,
            parent_mode=parent_mode,
            actor=actor,
            source_ip=source_ip,
            request_id=None,
        )

    async def _submit_unlocked(
        self,
        agent: str,
        cleaned: str,
        *,
        mode: str | None = None,
        provider: str | None = None,
        attach_screenshot: bool = False,
        attachment_jpeg: bytes | None = None,
        auto_send: bool = True,
        parent_local_id: int | None = None,
        resume_session_id: str | None = None,
        parent_mode: str | None = None,
        actor: str = "mobile",
        source_ip: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        pkg = sys.modules["pilot.agents"]
        gen = self.stop_gate.snapshot()
        aid = (agent or self.cfg.default_agent or "codex").strip().lower()

        if aid == "freefall":
            return await self.brain.submit_task(
                cleaned,
                mode=mode,
                provider=provider,
                parent_local_id=parent_local_id,
                actor=actor,
                source_ip=source_ip,
                request_id=request_id,
            )

        if aid == "codex":
            return await self._submit_codex(
                cleaned,
                attach_screenshot=attach_screenshot,
                attachment_jpeg=attachment_jpeg,
                parent_local_id=parent_local_id,
                resume_session_id=resume_session_id,
                parent_mode=parent_mode,
                actor=actor,
                source_ip=source_ip,
                generation=gen,
                request_id=request_id,
            )

        # Fast-path desktop open ONLY allowed for Antigravity (explicit desktop-control agent)
        if parent_local_id is None and resume_session_id is None and aid == "antigravity":
            plan = await asyncio.to_thread(
                pkg.detect_instant_desktop_action,
                cleaned,
                launcher_dir=Path(self.cfg.launcher_dir),
            )
            if not self.stop_gate.is_valid(gen):
                raise ControlLockedError("任务派发期间已被急停拦截")
            if plan is not None:
                rec = self.ledger.create_task(
                    cleaned,
                    agent=aid,
                    mode="极速直达",
                    provider=f"desktop:{plan['kind']}",
                    state="active",
                    actor=actor,
                    request_id=request_id,
                )
                committed = await asyncio.to_thread(
                    pkg.execute_instant_desktop_action,
                    plan,
                    stop_gate=self.stop_gate,
                    generation=gen,
                )
                if not committed:
                    rec = self.ledger.update_task(
                        rec["local_id"],
                        state="stopped",
                        outcome="stopped",
                        reply="急停已拦截，未启动浏览器或软件",
                    ) or rec
                    self.bus.publish("task.stopped", local_id=rec["local_id"], agent=aid, state="stopped", outcome="stopped")
                    return rec
                rec = self.ledger.update_task(
                    rec["local_id"],
                    state="done",
                    outcome="launch_requested",
                    reply=plan["reply"],
                ) or rec
                self.ledger.audit(
                    actor=actor,
                    action="instant_desktop",
                    target=cleaned,
                    risk="low",
                    outcome="launch_requested",
                    source_ip=source_ip,
                    detail={"kind": plan["kind"], "title": plan["title"]},
                )
                self.bus.publish(
                    "task.relayed",
                    local_id=rec["local_id"],
                    agent=aid,
                    state="done",
                    outcome="launch_requested",
                    reply=plan["reply"],
                )
                return rec

        if not self.stop_gate.is_valid(gen):
            raise ControlLockedError("任务派发期间已被急停拦截")

        if aid == "antigravity":
            return await self._submit_antigravity(
                cleaned,
                auto_send=auto_send,
                parent_local_id=parent_local_id,
                actor=actor,
                source_ip=source_ip,
                generation=gen,
                request_id=request_id,
            )
        if aid in ("dsh", "workbuddy", "doubao"):
            return await self._submit_gui_relay(
                aid,
                cleaned,
                auto_send=auto_send,
                actor=actor,
                source_ip=source_ip,
                generation=gen,
                request_id=request_id,
            )
        raise ValueError(f"不支持的智能体：{aid}")

    async def reply_task(
        self,
        local_id: int,
        reply_text: str,
        *,
        attach_screenshot: bool = False,
        attachment_jpeg: bytes | None = None,
        actor: str = "mobile",
        source_ip: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        orig = self.ledger.get_task(local_id)
        if orig is None:
            raise KeyError("task not found")
        cleaned = reply_text.strip()
        if not cleaned:
            raise ValueError("回复内容不能为空")

        if request_id:
            existing = self.ledger.find_by_request_id(actor, request_id)
            if existing is not None:
                return existing

        aid = orig.get("agent") or "freefall"
        if aid == "freefall":
            if request_id:
                req_key = (actor, request_id.strip())
                lock = self._request_locks.setdefault(req_key, asyncio.Lock())
                async with lock:
                    try:
                        existing = self.ledger.find_by_request_id(actor, request_id)
                        if existing is not None:
                            return existing
                        return await self.brain.answer_task(
                            local_id,
                            cleaned,
                            actor=actor,
                            source_ip=source_ip,
                            request_id=request_id,
                        )
                    finally:
                        if not lock.locked():
                            self._request_locks.pop(req_key, None)
            return await self.brain.answer_task(
                local_id,
                cleaned,
                actor=actor,
                source_ip=source_ip,
                request_id=request_id,
            )

        # Submit child task FIRST; ONLY record `answer` on parent after child is accepted
        new_rec = await self.submit(
            aid,
            cleaned,
            attach_screenshot=attach_screenshot,
            attachment_jpeg=attachment_jpeg,
            parent_local_id=local_id,
            resume_session_id=orig.get("session_id"),
            parent_mode=orig.get("mode"),
            actor=actor,
            source_ip=source_ip,
            request_id=request_id,
        )
        self.ledger.update_task(local_id, answer=cleaned)
        return new_rec

    # -- Unified Emergency Stop Across ALL Brains ---------------------------

    async def emergency_stop_all(self, *, actor: str = "mobile", source_ip: str | None = None) -> dict[str, Any]:
        """Single authoritative global Emergency Stop."""
        pkg = sys.modules["pilot.agents"]
        t0 = time.monotonic()
        self.stop_gate.trip()
        released = self.brain.executor.release_all()
        local_block_ms = int((time.monotonic() - t0) * 1000)

        cancelled_confirms = self.ledger.cancel_all_pending_confirms(f"estop:{actor}")
        for c in cancelled_confirms:
            if c.get("kind") == "freefall":
                self.brain._pending_confirm_ids.discard(c["confirm_id"])
                if self.brain.connected and self.brain._ws is not None:
                    try:
                        await self.brain._ws_send_json("confirm.reply", confirm_id=c["confirm_id"], approved=False)
                    except Exception:
                        pass
            self.bus.publish("confirm.resolved", confirm_id=c["confirm_id"], kind=c.get("kind"), status="cancelled")

        t_ext0 = time.monotonic()
        killed_agents: list[int] = []
        task_receipts: list[dict[str, Any]] = []
        all_external_confirmed = True

        # 1) Managed local subprocesses (codex / agy_cli)
        for lid, proc in list(self._running_procs.items()):
            rec = self.ledger.get_task(lid)
            agent_name = (rec or {}).get("agent", "codex")
            confirmed_dead = proc.returncode is not None
            if not confirmed_dead and proc.pid:
                pkg._kill_pid_tree(proc.pid)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                    confirmed_dead = True
                except Exception:
                    confirmed_dead = proc.returncode is not None
            if confirmed_dead:
                killed_agents.append(lid)
                self.ledger.update_task(lid, state="stopped", outcome="stopped")
                task_receipts.append({"local_id": lid, "agent": agent_name, "status": "stopped", "detail": "子进程已确认终止"})
            else:
                all_external_confirmed = False
                self.ledger.update_task(
                    lid,
                    state="stale_unknown",
                    outcome=None,
                    stale_reason="已发送终止信号，但未能确认子进程完全退出，请检查电脑",
                )
                task_receipts.append({"local_id": lid, "agent": agent_name, "status": "stale_unknown", "detail": "未能确认子进程退出"})
            self._running_procs.pop(lid, None)

        # 2) Wait cleanly for mid-spawn tasks (so newly spawned PIDs are killed & reaped, NEVER orphaned)
        await_spawning: list[tuple[int, asyncio.Task[Any]]] = []
        cancelled_bg: list[asyncio.Task[Any]] = []
        for lid, task in list(self._running_tasks.items()):
            if lid in self._spawning_tasks and not task.done():
                await_spawning.append((lid, task))
            else:
                if not task.done():
                    task.cancel()
                    cancelled_bg.append(task)
                self._running_tasks.pop(lid, None)

        if await_spawning:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*(t for _, t in await_spawning), return_exceptions=True),
                    timeout=2.5,
                )
            except TimeoutError:
                for lid, task in await_spawning:
                    if not task.done():
                        task.cancel()
                        all_external_confirmed = False
                        self.ledger.update_task(
                            lid,
                            state="stale_unknown",
                            outcome=None,
                            stale_reason="子进程正在启动且未能在 2.5s 内确认中止，请核查电脑",
                        )
            finally:
                for lid, _ in await_spawning:
                    self._running_tasks.pop(lid, None)

        if cancelled_bg:
            await asyncio.gather(*cancelled_bg, return_exceptions=True)

        # 3) Inspect any still-active OR already-stale_unknown non-freefall tasks
        for stale_t in self.ledger.list_stale_pilot_tasks():
            aid = stale_t.get("agent") or "freefall"
            if aid == "freefall":
                continue
            all_external_confirmed = False
            task_receipts.append({
                "local_id": stale_t["local_id"],
                "agent": aid,
                "status": "stale_unknown",
                "detail": stale_t.get("stale_reason") or "先前急停未能确认外部状态，仍需核查电脑",
            })

        for active in self.ledger.list_active_pilot_tasks():
            aid = active.get("agent") or "freefall"
            if aid == "freefall":
                continue
            lid = active["local_id"]
            if aid == "antigravity":
                all_external_confirmed = False
                self.ledger.update_task(
                    lid,
                    state="stale_unknown",
                    outcome=None,
                    stale_reason="已停止本机轮询，但 Antigravity 远端会话无法自动撤回，请在电脑核查",
                )
                task_receipts.append({
                    "local_id": lid,
                    "agent": "antigravity",
                    "status": "unconfirmed_external",
                    "detail": "Antigravity 远端会话无远程撤回接口，需在电脑核查",
                })
            elif aid in ("dsh", "workbuddy", "doubao"):
                task_receipts.append({
                    "local_id": lid,
                    "agent": aid,
                    "status": "stopped",
                    "detail": "已通过本机代次锁拦截后续按键",
                })

        if self.codex_sandbox == "danger-full-access":
            self.codex_sandbox = "workspace-write"

        # 4) Freefall Brain stop (suppress duplicate stop.result event; we publish once below)
        ff_res = await self.brain.emergency_stop(
            actor=actor,
            source_ip=source_ip,
            publish_event=False,
            already_tripped=True,
        )
        confirm_ms = int((time.monotonic() - t_ext0) * 1000)
        if not ff_res.get("brain_stop_confirmed", True):
            all_external_confirmed = False
        task_receipts.extend(ff_res.get("tasks") or [])

        stop_status = "confirmed" if all_external_confirmed else "partial"
        via = ff_res.get("via", "local_killswitch")
        if stop_status != "confirmed" and via == "local_killswitch":
            via = "local_only_unconfirmed"

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        merged = {
            "ok": stop_status == "confirmed",
            "local_blocked": True,
            "stop_status": stop_status,
            "detail": (
                "已确认急停生效"
                if stop_status == "confirmed"
                else "本机已停止输入，但仍有外部任务未能确认停止，请核查电脑"
            ),
            "estop_locked": self.stop_gate.is_stopped,
            "generation": self.stop_gate.generation,
            "via": via,
            "local_block_ms": local_block_ms,
            "confirm_ms": confirm_ms,
            "elapsed_ms": elapsed_ms,
            "released": released or ff_res.get("released") or [],
            "mode": self.brain.mode,
            "codex_sandbox": self.codex_sandbox,
            "stopped_agent_tasks": killed_agents,
            "tasks": task_receipts,
        }
        self.ledger.audit(
            actor=actor,
            action="emergency_stop",
            target="all",
            risk="high",
            outcome=f"{stop_status}:{via}",
            source_ip=source_ip,
            detail=merged,
        )
        self.bus.publish("stop.result", **merged)
        return merged

    async def _notify(self, title: str, message: str, meta: dict[str, Any]) -> None:
        if self.notify_callback:
            try:
                await self.notify_callback(title, message, meta)
            except Exception:
                pass
