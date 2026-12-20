"""Antigravity adapter mixin (ConversationService API, agy CLI, or safe window relay fallback)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from ..desktop_actions import wrap_antigravity_prompt
from ..stop_gate import ControlLockedError


class AntigravityAdapterMixin:
    """Provides Antigravity transport discovery, ConversationService dispatch/polling, and agy CLI execution."""

    def _antigravity_transport(self) -> tuple[str, dict[str, Any]]:
        pkg = sys.modules["pilot.agents"]
        agy = pkg.discover_agy_bin(self.cfg.agy_bin)
        if agy:
            return "agy_cli", {"bin": str(agy)}
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if ls_addr and csrf:
            return "conversation_api", {"address": ls_addr}
        return "window_relay", {"hint": "核对窗口后发送给 Antigravity"}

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
        pkg = sys.modules["pilot.agents"]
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
                    pkg._kill_pid_tree(proc.pid)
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
