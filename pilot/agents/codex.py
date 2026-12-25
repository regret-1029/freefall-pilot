"""GPT / Codex CLI adapter mixin (streaming JSONL, sandbox isolation, screenshot attach, resume)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..stop_gate import ControlLockedError
from ..worktree import create_task_worktree


class CodexAdapterMixin:
    """Provides Codex CLI task submission and streaming subprocess management for AgentRouter."""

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
        requested_model: str | None = None,
        use_worktree: bool = False,
        compare_group: str | None = None,
    ) -> dict[str, Any]:
        pkg = sys.modules["pilot.agents"]
        codex_ov = self.orca.get_tool_override("codex").get("custom_path", "") if hasattr(self, "orca") else ""
        exe = pkg.discover_codex_bin(codex_ov or self.cfg.codex_bin)
        if exe is None:
            raise RuntimeError("未找到本机 codex.exe，请先安装并登录 ChatGPT / Codex")

        # Snapshot sandbox mode at submission time so later global changes never escalate this task
        sandbox = self.codex_sandbox
        if sandbox not in ("read-only", "workspace-write", "danger-full-access"):
            sandbox = "workspace-write"

        # Refuse silent fallback to Path.home() when agent_workdir is missing or invalid
        wd_raw = (self.cfg.agent_workdir or "").strip()
        if not wd_raw:
            raise ValueError("未配置项目工作目录（agent_workdir），请先在配置中指定有效目录")
        workdir = Path(wd_raw)
        if not workdir.exists() or not workdir.is_dir():
            raise ValueError(f"工作目录不存在：{workdir}，请先在配置中重新指定有效目录")

        # Verify resume never silently weakens sandbox isolation
        if resume_session_id:
            pm = (parent_mode or "").strip().lower()
            if sandbox == "read-only" and pm != "read-only":
                raise PermissionError("当前为只读模式，禁止续聊非只读历史会话，请新建只读对话")
            if sandbox == "workspace-write" and pm == "danger-full-access":
                raise PermissionError("原会话为全权限模式，当前安全模式禁止直接续聊，请新建安全模式对话")

        # Explicit previewed screenshot ONLY (never silently grab latest_frame)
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

            rec = self.ledger.create_task(
                text,
                agent="codex",
                session_id=resume_session_id,
                mode=sandbox,
                provider=f"configured:{requested_model}" if requested_model else "chatgpt:codex-cli",
                parent_local_id=parent_local_id,
                state="active",
                actor=actor,
                request_id=request_id,
                compare_group=compare_group,
            )
            local_id = rec["local_id"]

            effective_workdir = workdir
            wt_info: dict[str, Any] | None = None
            if use_worktree and not resume_session_id:
                try:
                    wt_info = await asyncio.to_thread(
                        create_task_worktree,
                        workdir,
                        self.cfg.resolved_data_dir(),
                        local_id,
                    )
                    effective_workdir = Path(wt_info["effective_workdir"])
                    rec = self.ledger.update_task(
                        local_id,
                        worktree_path=wt_info["worktree_path"],
                        worktree_branch=wt_info["branch"],
                        notes=[f"已创建隔离 Git Worktree 分支：{wt_info['branch']}"],
                    ) or rec
                except Exception as exc:
                    self.ledger.update_task(
                        local_id,
                        state="failed",
                        outcome="error",
                        reply=f"创建 Git Worktree 失败：{exc}",
                    )
                    raise

            if resume_session_id:
                cmd = [str(exe), "exec", "resume", resume_session_id, "--json", "--skip-git-repo-check"]
                if requested_model:
                    cmd.extend(["-m", requested_model])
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
                cmd = [str(exe), "exec", "--json", "--skip-git-repo-check", "-C", str(effective_workdir)]
                if requested_model:
                    cmd.extend(["-m", requested_model])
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

            self.power.acquire(f"codex-{local_id}")
            self.ledger.audit(
                actor=actor,
                action="agent_submit",
                target=text,
                risk="medium" if sandbox == "danger-full-access" else "low",
                outcome="started",
                source_ip=source_ip,
                detail={
                    "agent": "codex",
                    "local_id": local_id,
                    "sandbox": sandbox,
                    "resume": bool(resume_session_id),
                    "screenshot": bool(img_tmp),
                    "worktree_branch": wt_info["branch"] if wt_info else None,
                },
            )
            self.bus.publish(
                "task.created",
                local_id=local_id,
                agent="codex",
                source="pilot",
                parent_local_id=parent_local_id,
                text=text,
                mode=sandbox,
                compare_group=compare_group,
                worktree_branch=wt_info["branch"] if wt_info else None,
            )
            if wt_info is not None:
                getattr(self, "_worktree_tasks", set()).add(local_id)
            task = asyncio.create_task(
                self._run_codex_proc(local_id, cmd, img_tmp, generation),
                name=f"codex-{local_id}",
            )
            self._running_tasks[local_id] = task
            img_tmp = None  # ownership transferred to _run_codex_proc finally block
            return rec
        finally:
            if img_tmp is not None:
                try:
                    img_tmp.unlink(missing_ok=True)
                except Exception:
                    pass

    async def _run_codex_proc(
        self,
        local_id: int,
        cmd: list[str],
        img_tmp: Path | None,
        generation: int,
    ) -> None:
        pkg = sys.modules["pilot.agents"]
        final_messages: list[str] = []
        notes: list[str] = []
        thread_id: str | None = None
        reported_model: str | None = None
        workdir_lock = getattr(self, "_workdir_lock", None)
        wt_set = getattr(self, "_worktree_tasks", set())
        skip_workdir_lock = local_id in wt_set
        serialize = (not skip_workdir_lock) and bool(getattr(self, "orca", None) and self.orca.serialize_same_workdir)
        lock_acquired = False
        try:
            if serialize and workdir_lock is not None:
                if workdir_lock.locked():
                    self.ledger.update_task(local_id, state="queued", notes=["同工作区排队等待前序编程任务结束"])
                    self.bus.publish("task.queued", local_id=local_id, agent="codex", state="queued")
                await workdir_lock.acquire()
                lock_acquired = True
                if not self.stop_gate.is_valid(generation):
                    self.ledger.update_task(local_id, state="stopped", outcome="stopped", reply="排队期间急停已拦截 Codex 启动")
                    self.bus.publish("task.stopped", local_id=local_id, agent="codex", state="stopped", outcome="stopped")
                    return
                self.ledger.update_task(local_id, state="active")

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
                    pkg._kill_pid_tree(proc.pid)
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
                ev_model = (
                    ev.get("model")
                    or (ev.get("response") or {}).get("model")
                    or (ev.get("thread") or {}).get("model")
                )
                if isinstance(ev_model, str) and ev_model.strip() and ev_model.strip() != reported_model:
                    reported_model = ev_model.strip()
                    if hasattr(self, "orca"):
                        self.orca.record_runtime_model("codex", reported_model)
                    self.ledger.update_task(local_id, provider=f"runtime:{reported_model}")
                    self.bus.publish("task.model_reported", local_id=local_id, agent="codex", model=reported_model, model_source="runtime_reported")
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
            if lock_acquired and workdir_lock is not None:
                try:
                    workdir_lock.release()
                except Exception:
                    pass
            self._running_procs.pop(local_id, None)
            self._running_tasks.pop(local_id, None)
            getattr(self, "_worktree_tasks", set()).discard(local_id)
            self.power.release(f"codex-{local_id}")
            if img_tmp is not None:
                try:
                    img_tmp.unlink(missing_ok=True)
                except Exception:
                    pass
