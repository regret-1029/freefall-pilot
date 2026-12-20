"""Pluggable smart-brain takeover adapters (GPT/Codex CLI, Antigravity, Safe Foreground-Verified GUI Relay, Freefall)."""

from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from .brain_client import BrainSupervisor, EventBus
from .config import PilotConfig
from .desktop_actions import (
    detect_instant_desktop_action,
    execute_instant_desktop_action,
    wrap_antigravity_prompt,
)
from .ledger import Ledger
from .power import PowerKeepAwake
from .stop_gate import ControlLockedError, StopGate
from .wake import WakeManager

logger = logging.getLogger("pilot.agents")


_CODEX_BIN_CACHE: tuple[bool, Path | None] = (False, None)


def discover_codex_bin(explicit: str = "") -> Path | None:
    global _CODEX_BIN_CACHE
    if explicit and Path(explicit).exists():
        return Path(explicit)
    w = shutil.which("codex")
    if w:
        return Path(w)
    if _CODEX_BIN_CACHE[0]:
        return _CODEX_BIN_CACHE[1]
    found: Path | None = None
    # Windows Store OpenAI.Codex app ships codex.exe under WindowsApps (parent dir is not listable,
    # so resolve InstallLocation via Get-AppxPackage cleanly)
    if sys.platform == "win32":
        try:
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    "(Get-AppxPackage -Name 'OpenAI.Codex' | Select-Object -First 1 -ExpandProperty InstallLocation)",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            loc = proc.stdout.strip()
            if loc:
                cand = Path(loc) / "app" / "resources" / "codex.exe"
                if cand.exists():
                    found = cand
        except Exception:
            pass
    _CODEX_BIN_CACHE = (True, found)
    return found


def discover_agy_bin(explicit: str = "") -> Path | None:
    if explicit and Path(explicit).exists():
        return Path(explicit)
    w = shutil.which("agy")
    if w:
        return Path(w)
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cand = Path(local_app) / "agy" / "bin" / "agy.exe"
        if cand.exists():
            return cand
    return None


def _kill_pid_tree(pid: int) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            os.kill(pid, 9)
    except Exception:
        pass


class AgentRouter:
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

    def _antigravity_transport(self) -> tuple[str, dict[str, Any]]:
        agy = discover_agy_bin(self.cfg.agy_bin)
        if agy:
            return "agy_cli", {"bin": str(agy)}
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if ls_addr and csrf:
            return "conversation_api", {"address": ls_addr}
        return "window_relay", {"hint": "核对窗口后发送给 Antigravity"}

    def list_agents(self, wake_apps: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        codex_bin = discover_codex_bin(self.cfg.codex_bin)
        agy_mode, agy_info = self._antigravity_transport()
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
        gen = self.stop_gate.snapshot()
        aid = (agent or self.cfg.default_agent or "codex").strip().lower()

        # B1: Evaluate effective permissions FIRST — NEVER allow fast-path desktop execution
        # during Freefall dry-run/guide or Codex read-only/workspace-write!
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
                detect_instant_desktop_action,
                cleaned,
                launcher_dir=Path(self.cfg.launcher_dir),
            )
            # Re-verify generation immediately after async detection before ANY task creation or launch!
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
                    execute_instant_desktop_action,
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

        # C2: Submit child task FIRST; ONLY record `answer` on parent after child is accepted!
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

    # -- Codex Adapter ------------------------------------------------------

    async def _submit_codex(
        self,
        text: str,
        *,
        attach_screenshot: bool,
        attachment_jpeg: bytes | None,
        parent_local_id: int | None,
        resume_session_id: str | None,
        parent_mode: str | None,
        actor: str,
        source_ip: str | None,
        generation: int,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        exe = discover_codex_bin(self.cfg.codex_bin)
        if exe is None:
            raise RuntimeError("未找到本机 codex.exe，请先安装并登录 ChatGPT / Codex")

        # Snapshot sandbox mode at submission time so later global changes never escalate this task
        sandbox = self.codex_sandbox
        if sandbox not in ("read-only", "workspace-write", "danger-full-access"):
            sandbox = "workspace-write"

        # B1: Refuse silent fallback to Path.home() when agent_workdir is missing or invalid!
        wd_raw = (self.cfg.agent_workdir or "").strip()
        if not wd_raw:
            raise ValueError("未配置项目工作目录（agent_workdir），请先在配置中指定有效目录")
        workdir = Path(wd_raw)
        if not workdir.exists() or not workdir.is_dir():
            raise ValueError(f"工作目录不存在：{workdir}，请先在配置中重新指定有效目录")

        # B1: Verify resume never silently weakens sandbox isolation
        if resume_session_id:
            pm = (parent_mode or "").strip().lower()
            if sandbox == "read-only" and pm != "read-only":
                raise PermissionError("当前为只读模式，禁止续聊非只读历史会话，请新建只读对话")
            if sandbox == "workspace-write" and pm == "danger-full-access":
                raise PermissionError("原会话为全权限模式，当前安全模式禁止直接续聊，请新建安全模式对话")

        # B2: Explicit previewed screenshot ONLY (never silently grab latest_frame!)
        img_tmp: Path | None = None
        if attach_screenshot:
            if not attachment_jpeg:
                raise ValueError("附带截图前请先在界面预览并确认要发送的画面帧")
            fd, p = tempfile.mkstemp(prefix="pilot_screen_", suffix=".jpg")
            os.close(fd)
            img_tmp = Path(p)
            img_tmp.write_bytes(attachment_jpeg)

        try:
            if not self.stop_gate.is_valid(generation):
                raise ControlLockedError("急停已拦截 Codex 启动")

            if resume_session_id:
                cmd = [str(exe), "exec", "resume", resume_session_id, "--json", "--skip-git-repo-check"]
                if sandbox == "read-only":
                    cmd.extend(["-c", 'sandbox_mode="read-only"'])
                elif sandbox == "danger-full-access":
                    cmd.extend(["-c", 'approval_policy="never"'])
                else:
                    cmd.extend(["-c", 'sandbox_mode="workspace-write"', "-c", 'approvals_reviewer="auto_review"'])
                if img_tmp is not None:
                    cmd.extend(["-i", str(img_tmp)])
                cmd.append(text)
            else:
                cmd = [str(exe), "exec", "--json", "--skip-git-repo-check", "-C", str(workdir)]
                if sandbox == "read-only":
                    # NEVER pass --approve-for-me in read-only (codex-cli maps --approve-for-me to workspace-write!)
                    cmd.extend(["-s", "read-only"])
                elif sandbox == "danger-full-access":
                    cmd.extend(["-s", "danger-full-access", "-c", 'approval_policy="never"'])
                else:
                    cmd.extend(["-s", "workspace-write", "--approve-for-me"])
                if img_tmp is not None:
                    cmd.extend(["-i", str(img_tmp)])
                cmd.append(text)

            rec = self.ledger.create_task(
                text,
                agent="codex",
                session_id=resume_session_id,
                mode=sandbox,
                provider="chatgpt:codex-cli",
                parent_local_id=parent_local_id,
                state="active",
                actor=actor,
                request_id=request_id,
            )
            local_id = rec["local_id"]
            self.power.acquire(f"codex-{local_id}")
            self.ledger.audit(
                actor=actor,
                action="agent_submit",
                target=text,
                risk="medium" if sandbox == "danger-full-access" else "low",
                outcome="started",
                source_ip=source_ip,
                detail={"agent": "codex", "local_id": local_id, "sandbox": sandbox, "resume": bool(resume_session_id), "screenshot": bool(img_tmp)},
            )
            self.bus.publish(
                "task.created",
                local_id=local_id,
                agent="codex",
                source="pilot",
                parent_local_id=parent_local_id,
                text=text,
                mode=sandbox,
            )
            task = asyncio.create_task(self._run_codex_proc(local_id, cmd, img_tmp, generation), name=f"codex-{local_id}")
            self._running_tasks[local_id] = task
            img_tmp = None  # ownership transferred to _run_codex_proc finally block
            return rec
        finally:
            if img_tmp is not None:
                try:
                    img_tmp.unlink(missing_ok=True)
                except Exception:
                    pass

    async def _run_codex_proc(self, local_id: int, cmd: list[str], img_tmp: Path | None, generation: int) -> None:
        final_messages: list[str] = []
        notes: list[str] = []
        thread_id: str | None = None
        try:
            if not self.stop_gate.is_valid(generation):
                self.ledger.update_task(local_id, state="stopped", outcome="stopped", reply="急停已拦截 Codex 启动")
                self.bus.publish("task.stopped", local_id=local_id, agent="codex", state="stopped", outcome="stopped")
                return
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._spawning_tasks.add(local_id)
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    creationflags=creationflags,
                )
            finally:
                self._spawning_tasks.discard(local_id)
            if not self.stop_gate.is_valid(generation):
                if proc.pid:
                    _kill_pid_tree(proc.pid)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except Exception:
                        pass
                self.ledger.update_task(local_id, state="stopped", outcome="stopped", reply="启动瞬间已被急停终止")
                self.bus.publish("task.stopped", local_id=local_id, agent="codex", state="stopped", outcome="stopped")
                return
            self._running_procs[local_id] = proc
            assert proc.stdout is not None
            while True:
                raw_line = await proc.stdout.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                etype = ev.get("type", "")
                if etype == "thread.started" and ev.get("thread_id"):
                    thread_id = str(ev["thread_id"])
                    self.ledger.update_task(local_id, session_id=thread_id)
                elif etype == "item.completed":
                    item = ev.get("item") or {}
                    itype = item.get("type", "")
                    if itype == "agent_message" and item.get("text"):
                        msg_text = str(item["text"]).strip()
                        final_messages.append(msg_text)
                        self.ledger.update_task(local_id, reply=msg_text)
                        self.bus.publish("task.say", local_id=local_id, agent="codex", text=msg_text[:400])
                    elif itype == "command_execution":
                        c_str = str(item.get("command") or "")[:120]
                        rc = item.get("exit_code")
                        notes.append(f"cmd[{rc}]: {c_str}")
                        self.ledger.update_task(local_id, notes=notes[-12:])
                        self.bus.publish("task.running", local_id=local_id, agent="codex", notes=notes[-5:])
                    elif itype == "reasoning" and item.get("text"):
                        notes.append(f"思考: {str(item['text'])[:120]}")
                        self.ledger.update_task(local_id, notes=notes[-12:])
                elif etype == "error":
                    notes.append(f"error: {ev.get('message') or ev}")
                    self.ledger.update_task(local_id, notes=notes[-12:])

            rc = await proc.wait()
            stderr_txt = ""
            if proc.stderr:
                stderr_txt = (await proc.stderr.read()).decode("utf-8", errors="replace").strip()
            cur = self.ledger.get_task(local_id)
            if cur and cur["state"] in ("stopped", "stale_unknown"):
                return

            reply_text = "\n\n".join(final_messages).strip()
            if rc == 0:
                self.ledger.update_task(
                    local_id,
                    session_id=thread_id,
                    state="done",
                    outcome="completed",
                    reply=reply_text or "(已收到空回复)",
                    notes=notes[-12:],
                )
                self.bus.publish(
                    "task.completed",
                    local_id=local_id,
                    agent="codex",
                    state="done",
                    outcome="completed",
                    reply=reply_text[:400],
                )
                await self._notify("GPT / Codex · 已收到回复", (reply_text or "点开查看回复")[:140], {"local_id": local_id, "kind": "completed"})
            else:
                json_errs = [n.removeprefix("error: ").strip() for n in notes if n.startswith("error: ")]
                err_note = json_errs[-1] if json_errs else (stderr_txt[-300:] if stderr_txt else f"codex exited with code {rc}")
                if stderr_txt and err_note not in stderr_txt:
                    notes.append(stderr_txt[-200:])
                self.ledger.update_task(
                    local_id,
                    session_id=thread_id,
                    state="failed",
                    outcome="error",
                    reply=reply_text or err_note,
                    notes=notes[-12:],
                )
                self.bus.publish(
                    "task.failed",
                    local_id=local_id,
                    agent="codex",
                    state="failed",
                    outcome="error",
                    error=err_note,
                    reply=reply_text or err_note,
                )
                await self._notify("GPT / Codex · 执行失败", err_note[:140], {"local_id": local_id, "kind": "failed"})
        except asyncio.CancelledError:
            self.ledger.update_task(local_id, state="stopped", outcome="stopped")
            raise
        except Exception as exc:
            notes.append(f"exception: {exc}")
            self.ledger.update_task(local_id, state="failed", outcome="error", notes=notes[-12:])
        finally:
            self._running_procs.pop(local_id, None)
            self._running_tasks.pop(local_id, None)
            self.power.release(f"codex-{local_id}")
            if img_tmp is not None:
                try:
                    img_tmp.unlink(missing_ok=True)
                except Exception:
                    pass

    # -- Antigravity Adapter ------------------------------------------------

    async def _submit_antigravity(
        self,
        text: str,
        *,
        auto_send: bool,
        parent_local_id: int | None,
        actor: str,
        source_ip: str | None,
        generation: int,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.stop_gate.is_valid(generation):
            raise ControlLockedError("急停已拦截 Antigravity 启动")
        mode, info = self._antigravity_transport()
        if not self.stop_gate.is_valid(generation):
            raise ControlLockedError("急停已拦截 Antigravity 启动")

        if mode == "conversation_api":
            ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
            csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
            proj_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
            rec = self.ledger.create_task(
                text,
                agent="antigravity",
                mode="原生直连",
                provider="antigravity",
                parent_local_id=parent_local_id,
                state="active",
                actor=actor,
                request_id=request_id,
            )
            local_id = rec["local_id"]
            if not self.stop_gate.is_valid(generation):
                rec = self.ledger.update_task(local_id, state="stopped", outcome="stopped", reply="急停已拦截，未启动 Antigravity") or rec
                self.bus.publish("task.stopped", local_id=local_id, agent="antigravity", state="stopped", outcome="stopped")
                return rec
            payload: dict[str, Any] = {
                "title": f"手机任务 #{local_id}",
                "model": "pro",
                "tags": ["freefall-pilot"],
                "prompt": [{"text": wrap_antigravity_prompt(text)}],
            }
            if proj_id:
                payload["projectId"] = proj_id
            headers = {
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            }
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    f"http://{ls_addr}/product.v1.ConversationService/CreateConversation",
                    headers=headers,
                    json=payload,
                )
            if r.status_code >= 300:
                self.ledger.update_task(local_id, state="failed", outcome="error", notes=[f"HTTP {r.status_code}"])
                raise RuntimeError(f"Antigravity 接口报错：HTTP {r.status_code}")
            body = r.json()
            conv = body.get("conversation") or {}
            cid = str(conv.get("id") or conv.get("conversationId") or "")
            # If E-Stop fired while CreateConversation was in flight, DO NOT mark done or start poller!
            if not self.stop_gate.is_valid(generation):
                rec = self.ledger.update_task(
                    local_id,
                    session_id=cid or None,
                    state="stale_unknown",
                    outcome=None,
                    stale_reason="请求在途期间触发了急停，Antigravity 远端会话无法自动撤回，请核查电脑",
                ) or rec
                self.bus.publish("task.stale", local_id=local_id, agent="antigravity", state="stale_unknown")
                return rec
            self.ledger.update_task(local_id, session_id=cid, notes=["已在 Antigravity 创建任务会话"])
            self.ledger.audit(actor=actor, action="agent_submit", target=text, outcome="started", source_ip=source_ip, detail={"agent": "antigravity", "conversation_id": cid})
            self.bus.publish("task.created", local_id=local_id, agent="antigravity", session_id=cid, text=text)
            if cid:
                task = asyncio.create_task(self._poll_antigravity_conv(local_id, ls_addr, csrf, cid), name=f"agy-{local_id}")
                self._running_tasks[local_id] = task
            return self.ledger.get_task(local_id) or rec

        if mode == "agy_cli":
            exe = info["bin"]
            rec = self.ledger.create_task(
                text,
                agent="antigravity",
                mode="命令行直连",
                provider="antigravity:agy",
                parent_local_id=parent_local_id,
                state="active",
                actor=actor,
                request_id=request_id,
            )
            local_id = rec["local_id"]
            if not self.stop_gate.is_valid(generation):
                rec = self.ledger.update_task(local_id, state="stopped", outcome="stopped", reply="急停已拦截，未启动 agy") or rec
                self.bus.publish("task.stopped", local_id=local_id, agent="antigravity", state="stopped", outcome="stopped")
                return rec
            self.ledger.audit(actor=actor, action="agent_submit", target=text, outcome="started", source_ip=source_ip, detail={"agent": "antigravity", "mode": "agy_cli"})
            self.bus.publish("task.created", local_id=local_id, agent="antigravity", text=text)
            task = asyncio.create_task(self._run_agy_cli(local_id, exe, text, generation), name=f"agy-cli-{local_id}")
            self._running_tasks[local_id] = task
            return rec

        # Fallback: foreground-verified safe window dispatch (never misfires into WeChat)
        return await self._submit_gui_relay(
            "antigravity",
            text,
            auto_send=auto_send,
            actor=actor,
            source_ip=source_ip,
            generation=generation,
            request_id=request_id,
        )

    @staticmethod
    def _read_antigravity_reply(cid: str) -> str:
        """Read the latest assistant text reply from Antigravity's local transcript."""
        app_data = os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or str(Path.home() / ".gemini" / "antigravity")
        logs_dir = Path(app_data) / "brain" / cid / ".system_generated" / "logs"
        tpath = logs_dir / "transcript_full.jsonl"
        if not tpath.exists():
            tpath = logs_dir / "transcript.jsonl"
        if not tpath.exists():
            return ""
        last_reply = ""
        try:
            for line in tpath.read_text(encoding="utf-8", errors="replace").splitlines()[-100:]:
                if not line.strip():
                    continue
                obj = json.loads(line)
                source = str(obj.get("source") or "").upper()
                etype = str(obj.get("type") or "").upper()
                role = str(obj.get("role") or obj.get("author") or "").lower()
                if (source == "MODEL" and etype == "PLANNER_RESPONSE") or role in ("assistant", "model"):
                    txt = obj.get("content") or obj.get("text")
                    if isinstance(txt, str) and txt.strip():
                        last_reply = txt.strip()
                    elif isinstance(txt, list):
                        parts = [str(p.get("text") or "") for p in txt if isinstance(p, dict)]
                        joined = "\n".join(p for p in parts if p).strip()
                        if joined:
                            last_reply = joined
        except Exception:
            pass
        return last_reply[-1500:]

    async def _poll_antigravity_conv(self, local_id: int, ls_addr: str, csrf: str, cid: str) -> None:
        headers = {
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        }
        seen_running = False
        started_t = time.monotonic()
        deadline = started_t + 600
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                while time.monotonic() < deadline:
                    await asyncio.sleep(2.5)
                    r = await client.post(
                        f"http://{ls_addr}/product.v1.ConversationService/GetConversation",
                        headers=headers,
                        json={"conversationId": cid},
                    )
                    if r.status_code != 200:
                        continue
                    conv = r.json().get("conversation") or {}
                    st = conv.get("state") or {}
                    run_state = str(st.get("runState") or conv.get("runState") or "").upper()
                    summary = str(st.get("summary") or (conv.get("annotations") or {}).get("title") or "")
                    if "RUNNING" in run_state:
                        seen_running = True
                    # Wait until it actually ran OR at least 8s passed before accepting IDLE
                    if ("IDLE" in run_state or "DONE" in run_state) and (seen_running or time.monotonic() - started_t > 8.0):
                        cur = self.ledger.get_task(local_id)
                        if cur and cur["state"] in ("stopped", "stale_unknown"):
                            return
                        reply_txt = self._read_antigravity_reply(cid) or summary or "Antigravity 本轮已处理完成，请在电脑画面查看"
                        self.ledger.update_task(
                            local_id,
                            state="done",
                            outcome="completed",
                            reply=reply_txt,
                        )
                        self.bus.publish("task.completed", local_id=local_id, agent="antigravity", state="done", outcome="completed", reply=reply_txt[:400])
                        await self._notify("Antigravity · 已收到回复", reply_txt[:140], {"local_id": local_id, "kind": "completed"})
                        return
        except asyncio.CancelledError:
            # Cancelling local polling NEVER proves remote Antigravity conversation stopped!
            cur = self.ledger.get_task(local_id)
            if cur and cur["state"] in ("active", "queued"):
                self.ledger.update_task(
                    local_id,
                    state="stale_unknown",
                    outcome=None,
                    stale_reason="已停止本机轮询，但 Antigravity 远端会话无法自动撤回，请查看电脑核实",
                )
            raise
        except Exception as exc:
            self.ledger.append_note(local_id, f"状态查询中断：{exc}")
        finally:
            self._running_tasks.pop(local_id, None)

    async def _run_agy_cli(self, local_id: int, exe: str, text: str, generation: int) -> None:
        workdir = Path(self.cfg.agent_workdir) if (self.cfg.agent_workdir and Path(self.cfg.agent_workdir).exists()) else Path.cwd()
        try:
            if not self.stop_gate.is_valid(generation):
                self.ledger.update_task(local_id, state="stopped", outcome="stopped", reply="急停已拦截，未启动 agy")
                self.bus.publish("task.stopped", local_id=local_id, agent="antigravity", state="stopped", outcome="stopped")
                return
            self._spawning_tasks.add(local_id)
            try:
                proc = await asyncio.create_subprocess_exec(
                    exe, "run", "--mode", "accept-edits", wrap_antigravity_prompt(text),
                    cwd=str(workdir),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            finally:
                self._spawning_tasks.discard(local_id)
            if not self.stop_gate.is_valid(generation):
                if proc.pid:
                    _kill_pid_tree(proc.pid)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except Exception:
                        pass
                self.ledger.update_task(local_id, state="stopped", outcome="stopped", reply="启动瞬间已被急停终止")
                self.bus.publish("task.stopped", local_id=local_id, agent="antigravity", state="stopped", outcome="stopped")
                return
            self._running_procs[local_id] = proc
            out_bytes, _ = await proc.communicate()
            cur = self.ledger.get_task(local_id)
            if cur and cur["state"] in ("stopped", "stale_unknown"):
                return
            out = out_bytes.decode("utf-8", errors="replace").strip()
            rc = proc.returncode or 0
            self.ledger.update_task(
                local_id,
                state="done" if rc == 0 else "failed",
                outcome="completed" if rc == 0 else "error",
                reply=out[-1500:] if out else f"agy exited {rc}",
            )
            self.bus.publish(
                "task.completed" if rc == 0 else "task.failed",
                local_id=local_id,
                agent="antigravity",
                state="done" if rc == 0 else "failed",
                outcome="completed" if rc == 0 else "error",
            )
        finally:
            self._running_procs.pop(local_id, None)
            self._running_tasks.pop(local_id, None)

    # -- Desktop GUI AI Window Relay (DSH / WorkBuddy / Doubao / Antigravity GUI) --

    async def _submit_gui_relay(
        self,
        app_id: str,
        text: str,
        *,
        auto_send: bool,
        actor: str,
        source_ip: str | None,
        generation: int,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        # Register task BEFORE spawning worker thread so E-Stop sees it immediately
        rec = self.ledger.create_task(
            text,
            agent=app_id,
            mode="核验窗口自动发送" if auto_send else "仅复制到剪贴板",
            provider=f"gui:{app_id}",
            state="active",
            actor=actor,
            request_id=request_id,
        )
        local_id = rec["local_id"]
        res = await asyncio.to_thread(
            self.wake.relay_instruction,
            app_id,
            text,
            auto_send=auto_send,
            generation=generation,
        )
        aborted = bool(res.get("aborted"))
        ok = bool(res.get("ok"))
        pasted = bool(res.get("pasted"))
        sent = bool(res.get("pasted_and_sent"))
        copied = bool(res.get("clipboard_copied"))
        reply_msg = str(res.get("message") or "")

        if aborted:
            state_val = "stopped"
            outcome_val = "stopped"
            evt_type = "task.stopped"
            audit_out = "aborted_estop"
        elif not ok:
            state_val = "failed"
            outcome_val = "error"
            evt_type = "task.failed"
            audit_out = "failed"
        elif sent:
            state_val = "done"
            outcome_val = "sent_unconfirmed"
            evt_type = "task.relayed"
            audit_out = "sent_unconfirmed"
        elif copied:
            state_val = "done"
            outcome_val = "copied"
            evt_type = "task.relayed"
            audit_out = "copied"
        else:
            state_val = "failed"
            outcome_val = "error"
            evt_type = "task.failed"
            audit_out = "failed"

        rec = self.ledger.update_task(
            local_id,
            state=state_val,
            outcome=outcome_val,
            reply=reply_msg,
            notes=[],
        ) or rec
        self.ledger.audit(
            actor=actor,
            action="gui_relay",
            target=f"{app_id}: {text[:200]}",
            risk="medium" if auto_send else "low",
            outcome=audit_out,
            source_ip=source_ip,
            detail={"pasted": pasted, "sent": sent, "aborted": aborted},
        )
        self.bus.publish(
            evt_type,
            local_id=local_id,
            agent=app_id,
            state=state_val,
            outcome=outcome_val,
            reply=reply_msg,
        )
        return rec

    # -- Unified Emergency Stop Across ALL Brains ---------------------------

    async def emergency_stop_all(self, *, actor: str = "mobile", source_ip: str | None = None) -> dict[str, Any]:
        """Single authoritative global Emergency Stop.

        1) Trips shared StopGate + increments generation + releases held inputs (<5ms).
        2) Cancels ALL pending confirms across all kinds in SQLite.
        3) Kills managed subprocesses and verifies exit; marks unconfirmable remote/external tasks stale_unknown.
        4) Calls Freefall Brain stop without double-publishing `stop.result`.
        5) Publishes ONE honest `stop.result` event with `local_blocked`, `stop_status`, and per-task receipts.
        """
        t0 = time.monotonic()
        self.stop_gate.trip()
        released = self.brain.executor.release_all()
        local_block_ms = int((time.monotonic() - t0) * 1000)

        # Cancel ALL pending confirms (freefall, command, mode, codex_sandbox) atomically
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
                _kill_pid_tree(proc.pid)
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
        #    and cancel other background polling tasks.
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
                # In-flight relay thread will see tripped StopGate and mark itself stopped,
                # record receipt as locally fenced
                task_receipts.append({
                    "local_id": lid,
                    "agent": aid,
                    "status": "stopped",
                    "detail": "已通过本机代次锁拦截后续按键",
                })

        # Drop Codex full-access back to workspace-write on emergency stop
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
