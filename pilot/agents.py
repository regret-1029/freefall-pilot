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
from .desktop_actions import try_instant_desktop_action, wrap_antigravity_prompt
from .ledger import Ledger
from .power import PowerKeepAwake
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
    ) -> None:
        self.cfg = cfg
        self.ledger = ledger
        self.bus = bus
        self.brain = brain
        self.wake = wake
        self.power = power
        self.notify_callback = notify_callback
        self._running_procs: dict[int, asyncio.subprocess.Process] = {}
        self._running_tasks: dict[int, asyncio.Task[Any]] = {}
        self.codex_sandbox: str = cfg.codex_sandbox if cfg.codex_sandbox in ("read-only", "workspace-write") else "workspace-write"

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
        auto_send: bool = True,
        parent_local_id: int | None = None,
        resume_session_id: str | None = None,
        actor: str = "mobile",
        source_ip: str | None = None,
    ) -> dict[str, Any]:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("任务内容不能为空")

        aid = (agent or self.cfg.default_agent or "codex").strip().lower()

        # Instant 0.1s real-Windows-desktop fast-path for unambiguous open-website / open-app / search
        if parent_local_id is None and resume_session_id is None and aid in ("antigravity", "codex", "freefall"):
            fast = await asyncio.to_thread(
                try_instant_desktop_action,
                cleaned,
                launcher_dir=Path(self.cfg.launcher_dir),
                execute=True,
            )
            if fast is not None:
                rec = self.ledger.create_task(
                    cleaned,
                    agent=aid,
                    mode="极速直达",
                    provider=f"desktop:{fast['kind']}",
                    state="done",
                )
                rec = self.ledger.update_task(
                    rec["local_id"],
                    outcome="completed",
                    reply=fast["reply"],
                ) or rec
                self.ledger.audit(
                    actor=actor,
                    action="instant_desktop",
                    target=cleaned,
                    risk="low",
                    outcome="ok",
                    source_ip=source_ip,
                    detail=fast,
                )
                self.bus.publish("task.completed", local_id=rec["local_id"], agent=aid, reply=fast["reply"])
                await self._notify("已直接在电脑打开", fast["reply"], {"local_id": rec["local_id"], "kind": "completed"})
                return rec

        if aid == "freefall":
            return await self.brain.submit_task(
                cleaned,
                mode=mode,
                provider=provider,
                parent_local_id=parent_local_id,
                actor=actor,
                source_ip=source_ip,
            )
        if aid == "codex":
            return await self._submit_codex(
                cleaned,
                attach_screenshot=attach_screenshot,
                parent_local_id=parent_local_id,
                resume_session_id=resume_session_id,
                actor=actor,
                source_ip=source_ip,
            )
        if aid == "antigravity":
            return await self._submit_antigravity(
                cleaned,
                auto_send=auto_send,
                parent_local_id=parent_local_id,
                actor=actor,
                source_ip=source_ip,
            )
        if aid in ("dsh", "workbuddy", "doubao"):
            return await self._submit_gui_relay(
                aid,
                cleaned,
                auto_send=auto_send,
                actor=actor,
                source_ip=source_ip,
            )
        raise ValueError(f"不支持的智能体：{aid}")

    async def reply_task(
        self,
        local_id: int,
        reply_text: str,
        *,
        attach_screenshot: bool = False,
        actor: str = "mobile",
        source_ip: str | None = None,
    ) -> dict[str, Any]:
        orig = self.ledger.get_task(local_id)
        if orig is None:
            raise KeyError("task not found")
        cleaned = reply_text.strip()
        if not cleaned:
            raise ValueError("回复内容不能为空")

        aid = orig.get("agent") or "freefall"
        if aid == "freefall":
            return await self.brain.answer_task(local_id, cleaned, actor=actor, source_ip=source_ip)

        self.ledger.update_task(local_id, answer=cleaned)
        return await self.submit(
            aid,
            cleaned,
            attach_screenshot=attach_screenshot,
            parent_local_id=local_id,
            resume_session_id=orig.get("session_id"),
            actor=actor,
            source_ip=source_ip,
        )

    # -- Codex Adapter ------------------------------------------------------

    async def _submit_codex(
        self,
        text: str,
        *,
        attach_screenshot: bool,
        parent_local_id: int | None,
        resume_session_id: str | None,
        actor: str,
        source_ip: str | None,
    ) -> dict[str, Any]:
        exe = discover_codex_bin(self.cfg.codex_bin)
        if exe is None:
            raise RuntimeError("未找到本机 codex.exe，请先安装并登录 ChatGPT / Codex")

        rec = self.ledger.create_task(
            text,
            agent="codex",
            session_id=resume_session_id,
            mode=self.codex_sandbox,
            provider="chatgpt:codex-cli",
            parent_local_id=parent_local_id,
            state="active",
        )
        local_id = rec["local_id"]
        self.power.acquire(f"codex-{local_id}")
        self.ledger.audit(
            actor=actor,
            action="agent_submit",
            target=text,
            risk="medium" if self.codex_sandbox == "danger-full-access" else "low",
            outcome="started",
            source_ip=source_ip,
            detail={"agent": "codex", "local_id": local_id, "resume": bool(resume_session_id), "screenshot": attach_screenshot},
        )
        self.bus.publish(
            "task.created",
            local_id=local_id,
            agent="codex",
            source="pilot",
            parent_local_id=parent_local_id,
            text=text,
            mode=self.codex_sandbox,
        )

        # Optionally write latest screen frame to a temp file for `codex exec -i`
        img_tmp: Path | None = None
        if attach_screenshot:
            frame = self.brain.latest_frame or await self.brain.push_single_frame()
            if frame is not None:
                fd, p = tempfile.mkstemp(prefix="pilot_screen_", suffix=".jpg")
                os.close(fd)
                img_tmp = Path(p)
                img_tmp.write_bytes(frame.jpeg)

        workdir = Path(self.cfg.agent_workdir)
        if not workdir.exists():
            workdir = Path.home()

        if resume_session_id:
            cmd = [str(exe), "exec", "resume", resume_session_id, "--json", "--skip-git-repo-check"]
            if self.codex_sandbox == "danger-full-access":
                cmd.extend(["-c", 'approval_policy="never"'])
            else:
                cmd.extend(["-c", 'approvals_reviewer="auto_review"'])
            if img_tmp is not None:
                cmd.extend(["-i", str(img_tmp)])
            cmd.append(text)
        else:
            cmd = [str(exe), "exec", "--json", "--skip-git-repo-check", "-C", str(workdir)]
            if self.codex_sandbox == "danger-full-access":
                cmd.extend(["-s", "danger-full-access", "-c", 'approval_policy="never"'])
            else:
                cmd.append("--approve-for-me")
            if img_tmp is not None:
                cmd.extend(["-i", str(img_tmp)])
            cmd.append(text)

        task = asyncio.create_task(self._run_codex_proc(local_id, cmd, img_tmp), name=f"codex-{local_id}")
        self._running_tasks[local_id] = task
        return rec

    async def _run_codex_proc(self, local_id: int, cmd: list[str], img_tmp: Path | None) -> None:
        final_messages: list[str] = []
        notes: list[str] = []
        thread_id: str | None = None
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=creationflags,
            )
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
            if cur and cur["state"] == "stopped":
                return

            reply_text = "\n\n".join(final_messages).strip()
            if rc == 0:
                self.ledger.update_task(
                    local_id,
                    session_id=thread_id,
                    state="done",
                    outcome="completed",
                    reply=reply_text or "(已完成，无文本回复)",
                    notes=notes[-12:],
                )
                self.bus.publish("task.completed", local_id=local_id, agent="codex", reply=reply_text[:400])
                await self._notify("GPT / Codex · 本轮已完成", (reply_text or "任务完成")[:140], {"local_id": local_id, "kind": "completed"})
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
                self.bus.publish("task.stopped", local_id=local_id, agent="codex", error=err_note)
                await self._notify("GPT / Codex · 执行失败", err_note[:140], {"local_id": local_id, "kind": "stopped"})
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
    ) -> dict[str, Any]:
        mode, info = self._antigravity_transport()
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
            )
            local_id = rec["local_id"]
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
            self.ledger.update_task(local_id, session_id=cid, notes=[f"已在 Antigravity 创建任务会话"])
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
            )
            local_id = rec["local_id"]
            self.ledger.audit(actor=actor, action="agent_submit", target=text, outcome="started", source_ip=source_ip, detail={"agent": "antigravity", "mode": "agy_cli"})
            self.bus.publish("task.created", local_id=local_id, agent="antigravity", text=text)
            task = asyncio.create_task(self._run_agy_cli(local_id, exe, text), name=f"agy-cli-{local_id}")
            self._running_tasks[local_id] = task
            return rec

        # Fallback: foreground-verified safe window dispatch (never misfires into WeChat)
        return await self._submit_gui_relay("antigravity", text, auto_send=auto_send, actor=actor, source_ip=source_ip)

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
                        reply_txt = self._read_antigravity_reply(cid) or summary or "Antigravity 本轮已处理完成，请在电脑画面查看"
                        self.ledger.update_task(
                            local_id,
                            state="done",
                            outcome="completed",
                            reply=reply_txt,
                        )
                        self.bus.publish("task.completed", local_id=local_id, agent="antigravity", reply=reply_txt[:400])
                        await self._notify("Antigravity · 已完成", reply_txt[:140], {"local_id": local_id, "kind": "completed"})
                        return
        except asyncio.CancelledError:
            self.ledger.update_task(local_id, state="stopped", outcome="stopped")
            raise
        except Exception as exc:
            self.ledger.append_note(local_id, f"状态查询中断：{exc}")
        finally:
            self._running_tasks.pop(local_id, None)

    async def _run_agy_cli(self, local_id: int, exe: str, text: str) -> None:
        workdir = Path(self.cfg.agent_workdir) if Path(self.cfg.agent_workdir).exists() else Path.home()
        try:
            proc = await asyncio.create_subprocess_exec(
                exe, "run", "--mode", "accept-edits", wrap_antigravity_prompt(text),
                cwd=str(workdir),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._running_procs[local_id] = proc
            out_bytes, _ = await proc.communicate()
            out = out_bytes.decode("utf-8", errors="replace").strip()
            rc = proc.returncode or 0
            self.ledger.update_task(
                local_id,
                state="done" if rc == 0 else "failed",
                outcome="completed" if rc == 0 else "error",
                reply=out[-1500:] if out else f"agy exited {rc}",
            )
            self.bus.publish("task.completed" if rc == 0 else "task.stopped", local_id=local_id, agent="antigravity")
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
    ) -> dict[str, Any]:
        res = await asyncio.to_thread(self.wake.relay_instruction, app_id, text, auto_send=auto_send)
        ok = bool(res.get("ok"))
        rec = self.ledger.create_task(
            text,
            agent=app_id,
            mode="核验窗口自动发送" if auto_send else "仅复制到剪贴板",
            provider=f"gui:{app_id}",
            state="done" if ok else "failed",
        )
        rec = self.ledger.update_task(
            rec["local_id"],
            outcome="completed" if ok else "error",
            reply=str(res.get("message") or ""),
            notes=[],
        ) or rec
        self.ledger.audit(
            actor=actor,
            action="gui_relay",
            target=f"{app_id}: {text[:200]}",
            risk="medium" if auto_send else "low",
            outcome="ok" if ok else "failed",
            source_ip=source_ip,
        )
        self.bus.publish("task.completed" if ok else "task.stopped", local_id=rec["local_id"], agent=app_id, reply=rec.get("reply"))
        return rec

    # -- Unified Emergency Stop Across ALL Brains ---------------------------

    async def emergency_stop_all(self, *, actor: str = "mobile", source_ip: str | None = None) -> dict[str, Any]:
        killed_agents: list[int] = []
        for lid, proc in list(self._running_procs.items()):
            if proc.returncode is None and proc.pid:
                _kill_pid_tree(proc.pid)
                killed_agents.append(lid)
            self.ledger.update_task(lid, state="stopped", outcome="stopped")
            self._running_procs.pop(lid, None)
        for lid, task in list(self._running_tasks.items()):
            if not task.done():
                task.cancel()
            self._running_tasks.pop(lid, None)
        # Drop Codex full-access back to workspace-write on emergency stop
        if self.codex_sandbox == "danger-full-access":
            self.codex_sandbox = "workspace-write"

        ff_res = await self.brain.emergency_stop(actor=actor, source_ip=source_ip)
        ff_res["stopped_agent_tasks"] = killed_agents
        ff_res["codex_sandbox"] = self.codex_sandbox
        return ff_res

    async def _notify(self, title: str, message: str, meta: dict[str, Any]) -> None:
        if self.notify_callback:
            try:
                await self.notify_callback(title, message, meta)
            except Exception:
                pass
