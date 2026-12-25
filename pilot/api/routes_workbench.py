"""Unified Multi-AI Workbench, Parallel Compare, Cross-AI Handoff, Git Worktree Diff/Merge, AI Window Dock & SSE."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from ..agents.router import ModelUnsupportedError
from ..desktop_actions import execute_builtin_voice_command
from ..orca import resolve_voice_intent
from ..security import classify_command
from ..stop_gate import ControlLockedError
from ..window_dock import dock_ai_window
from ..worktree import discard_worktree, get_worktree_diff, git_repo_info, merge_worktree_to_main
from .schemas import (
    TaskAnswerRequest,
    WindowDockRequest,
    WorkbenchCompareRequest,
    WorkbenchHandoffRequest,
    WorkbenchSendRequest,
    WorkbenchVoiceStopRequest,
    WorktreeMergeRequest,
)
from .state import COOKIE_NAME, AuthContext, PilotAppState, _is_loopback_request


def register_workbench_routes(app: FastAPI, state: PilotAppState, auth: AuthContext) -> None:
    def _require_device_or_loopback(request: Request) -> tuple[str, str]:
        raw_tok = request.cookies.get(COOKIE_NAME) or request.headers.get("x-pilot-token", "")
        if raw_tok:
            return auth.require_device_or_internal(request, allow_internal=True)
        if _is_loopback_request(request):
            return "local-pc", "127.0.0.1"
        return auth.require_device_or_internal(request, allow_internal=True)

    @app.get("/api/v1/workbench/state")
    async def workbench_state(request: Request, limit: int = 60) -> dict[str, Any]:
        actor, _ = _require_device_or_loopback(request)
        if not state._cached_wake_apps:
            await state.refresh_caches_once()
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        wd_raw = (state.cfg.agent_workdir or "").strip()
        git_info = await asyncio.to_thread(git_repo_info, Path(wd_raw)) if wd_raw else {"is_git": False, "reason": "未配置工作目录"}
        tasks = state.ledger.list_tasks(limit=max(1, min(limit, 120)))
        return {
            "ok": True,
            "actor": actor,
            "estop_locked": state.stop_gate.is_stopped,
            "tools": tools,
            "roles": state.orca.get_roles(tools),
            "selection": state.orca.get_selection(actor, tools, default_agent=state.cfg.default_agent),
            "wake_apps": state._cached_wake_apps,
            "git": git_info,
            "tasks": tasks,
            "pending_confirms": state.ledger.list_pending_confirms(),
            "voice": {
                **state.mic.status(),
                "asr": state.asr_capabilities_snapshot(),
            },
        }

    @app.post("/api/v1/workbench/send")
    async def workbench_send(req: WorkbenchSendRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_loopback(request)
        try:
            state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        if not req.text.strip():
            raise HTTPException(status_code=400, detail="指令内容不能为空")
        try:
            rec = await state.agents.submit(
                req.agent,
                req.text,
                role=req.role,
                requested_model=req.requested_model,
                parent_local_id=req.parent_local_id,
                resume_session_id=req.resume_session_id,
                auto_send=req.auto_send,
                use_worktree=req.use_worktree,
                actor=actor,
                source_ip=ip,
                request_id=req.request_id,
            )
            return {"ok": True, "task": rec}
        except ModelUnsupportedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/v1/workbench/reply/{local_id}")
    async def workbench_reply(local_id: int, req: TaskAnswerRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_loopback(request)
        try:
            state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        try:
            rec = await state.agents.reply_task(
                local_id,
                req.answer,
                actor=actor,
                source_ip=ip,
                request_id=req.request_id,
            )
            return {"ok": True, "task": rec}
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/v1/workbench/compare")
    async def workbench_compare(req: WorkbenchCompareRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_loopback(request)
        try:
            res = await state.agents.submit_compare(
                req.text,
                req.agents,
                models=req.models,
                use_worktree=req.use_worktree,
                actor=actor,
                source_ip=ip,
                request_id=req.request_id,
            )
            return res
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/v1/workbench/handoff")
    async def workbench_handoff(req: WorkbenchHandoffRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_loopback(request)
        try:
            rec = await state.agents.handoff_task(
                req.source_local_id,
                req.target_agent,
                instruction=req.instruction,
                requested_model=req.requested_model,
                use_worktree=req.use_worktree,
                actor=actor,
                source_ip=ip,
                request_id=req.request_id,
            )
            return {"ok": True, "task": rec}
        except ModelUnsupportedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/v1/workbench/tasks/{local_id}/diff")
    async def workbench_task_diff(local_id: int, request: Request) -> dict[str, Any]:
        _require_device_or_loopback(request)
        rec = state.ledger.get_task(local_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="未找到该任务")
        wt_path = str(rec.get("worktree_path") or "").strip()
        if not wt_path:
            return {"ok": False, "exists": False, "detail": "该任务未使用 Git Worktree 隔离分支"}
        diff = await asyncio.to_thread(get_worktree_diff, Path(wt_path))
        diff["local_id"] = local_id
        diff["branch"] = rec.get("worktree_branch") or ""
        return diff

    @app.post("/api/v1/workbench/tasks/{local_id}/merge")
    async def workbench_task_merge(local_id: int, req: WorktreeMergeRequest, request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="合并隔离分支代码仅限在电脑端操作")
        rec = state.ledger.get_task(local_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="未找到该任务")
        wt_path = str(rec.get("worktree_path") or "").strip()
        branch = str(rec.get("worktree_branch") or "").strip()
        if not wt_path or not branch:
            raise HTTPException(status_code=400, detail="该任务没有可合并的隔离分支")
        wd_raw = (state.cfg.agent_workdir or "").strip()
        if not wd_raw:
            raise HTTPException(status_code=400, detail="未配置主项目工作目录")
        msg = req.commit_message.strip() or f"feat(pilot): apply task #{local_id} from {branch}"
        try:
            res = await asyncio.to_thread(
                merge_worktree_to_main,
                Path(wd_raw),
                Path(wt_path),
                branch,
                commit_msg=msg,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        state.ledger.update_task(local_id, worktree_path="", notes=[*(rec.get("notes") or []), f"已合并分支 {branch} 到主工作区"])
        state.ledger.audit(actor="local-pc", action="worktree_merge", target=f"#{local_id}:{branch}", risk="medium", outcome="merged", source_ip="127.0.0.1")
        state.bus.publish("worktree.merged", local_id=local_id, branch=branch)
        return res

    @app.post("/api/v1/workbench/tasks/{local_id}/discard")
    async def workbench_task_discard(local_id: int, request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="丢弃隔离分支仅限在电脑端操作")
        rec = state.ledger.get_task(local_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="未找到该任务")
        wt_path = str(rec.get("worktree_path") or "").strip()
        branch = str(rec.get("worktree_branch") or "").strip()
        if not wt_path and not branch:
            raise HTTPException(status_code=400, detail="该任务没有可清理的隔离分支")
        wd_raw = (state.cfg.agent_workdir or "").strip() or str(Path(wt_path).parent)
        res = await asyncio.to_thread(discard_worktree, Path(wd_raw), Path(wt_path), branch)
        state.ledger.update_task(local_id, worktree_path="", notes=[*(rec.get("notes") or []), f"已丢弃隔离分支 {branch}"])
        state.ledger.audit(actor="local-pc", action="worktree_discard", target=f"#{local_id}:{branch}", risk="low", outcome="discarded", source_ip="127.0.0.1")
        state.bus.publish("worktree.discarded", local_id=local_id, branch=branch)
        return res

    @app.post("/api/v1/workbench/dock")
    async def workbench_dock(req: WindowDockRequest, request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="桌面窗口分屏停靠仅限在电脑端操作")
        try:
            gen = state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        try:
            res = await asyncio.to_thread(
                dock_ai_window,
                req.app_id,
                action=req.action,
                wake=state.wake,
                stop_gate=state.stop_gate,
                generation=gen,
            )
            return res
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc

    @app.get("/api/v1/workbench/voice/status")
    async def workbench_voice_status(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="本机麦克风录音仅限电脑端本地访问")
        return {
            "ok": True,
            **state.mic.status(),
            "asr": state.asr_capabilities_snapshot(),
        }

    @app.post("/api/v1/workbench/voice/start")
    async def workbench_voice_start(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="本机麦克风录音仅限电脑端本地访问")
        try:
            state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        asr_snap = state.asr_capabilities_snapshot()
        if not asr_snap.get("pc_asr_ready"):
            raise HTTPException(status_code=503, detail="本机未就绪离线语音识别模型（SenseVoice）")
        try:
            st = await asyncio.to_thread(state.mic.start)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        state.bus.publish("voice.state", state="listening", actor="local-pc")
        return {"ok": True, **st}

    @app.post("/api/v1/workbench/voice/stop")
    async def workbench_voice_stop(request: Request, req: WorkbenchVoiceStopRequest | None = None) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="本机麦克风录音仅限电脑端本地访问")
        opts = req or WorkbenchVoiceStopRequest()
        if opts.cancel:
            await asyncio.to_thread(state.mic.cancel)
            state.bus.publish("voice.state", state="idle", actor="local-pc")
            return {"ok": True, "cancelled": True, "text": ""}

        t0 = time.perf_counter()
        wav_bytes, duration_s = await asyncio.to_thread(state.mic.stop)
        if not wav_bytes or duration_s < 0.15:
            state.bus.publish("voice.state", state="idle", actor="local-pc")
            return {"ok": False, "text": "", "duration_s": duration_s, "message": "说话时间太短，请多说一会再松手"}

        state.bus.publish("voice.state", state="transcribing", actor="local-pc")
        try:
            res = await state.launcher.transcribe_wav(wav_bytes)
            if not res.get("ok") and state.asr.available():
                msg = str(res.get("message") or "")
                if "不可达" in msg or "尚未升级" in msg or not res.get("text"):
                    res = await state.asr.transcribe_wav(wav_bytes)
            elif not res.get("ok") and not state.asr.available():
                res = {"ok": False, "text": "", "message": "本机未找到离线语音识别模型"}
        finally:
            state.bus.publish("voice.state", state="idle", actor="local-pc")

        transcript = str(res.get("text") or "").strip()
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        state.telemetry.record_ms("voice_asr_ms", float(elapsed_ms), error=not bool(res.get("ok")))
        state.ledger.audit(
            actor="local-pc",
            action="pc_voice_transcribe",
            target=f"{len(wav_bytes)}B/{duration_s}s/{elapsed_ms}ms",
            outcome="ok" if res.get("ok") else "failed",
            source_ip="127.0.0.1",
            detail={"text": transcript[:120]},
        )
        if not res.get("ok") or not transcript:
            return {
                "ok": False,
                "text": "",
                "duration_s": duration_s,
                "elapsed_ms": elapsed_ms,
                "message": str(res.get("message") or "未听清，请靠近电脑麦克风再试一次"),
            }

        intent: dict[str, Any] = {"kind": "normal", "payload": transcript}
        pc_cmd_result: dict[str, Any] | None = None
        if opts.resolve_intent:
            if not state._cached_wake_apps:
                await state.refresh_caches_once()
            tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
            roles = state.orca.role_map(tools)
            intent = resolve_voice_intent(transcript, tools, roles)
            if intent.get("kind") == "pc_command":
                cmd_text = str(intent.get("payload") or "").strip()
                if cmd_text:
                    risk = classify_command(cmd_text)
                    if risk.level == "low":
                        try:
                            gen = state.stop_gate.snapshot()
                            builtin = await asyncio.to_thread(
                                execute_builtin_voice_command,
                                cmd_text,
                                injector=state.executor.injector,
                                stop_gate=state.stop_gate,
                                generation=gen,
                                launcher_dir=Path(state.cfg.launcher_dir),
                                allow_high_risk=False,
                            )
                            if builtin is not None:
                                pc_cmd_result = builtin
                        except ControlLockedError as exc:
                            pc_cmd_result = {"ok": False, "message": str(exc)}

        return {
            "ok": True,
            "text": transcript,
            "duration_s": duration_s,
            "elapsed_ms": elapsed_ms,
            "intent": intent,
            "pc_command_result": pc_cmd_result,
        }

    @app.get("/api/v1/workbench/events")
    async def workbench_events(request: Request) -> StreamingResponse:
        _require_device_or_loopback(request)
        _backlog, q = state.bus.subscribe(None)

        async def _gen():
            try:
                yield f"data: {json.dumps({'type': 'hello', 'estop_locked': state.stop_gate.is_stopped}, ensure_ascii=False)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                state.bus.unsubscribe(q)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
