"""Cockpit status, agents, tasks, E-Stop/resume, confirmations, modes, and system command routes."""

from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .. import __version__
from ..agents.router import ModelUnsupportedError
from ..desktop_actions import detect_instant_desktop_action, execute_builtin_voice_command, execute_instant_desktop_action
from ..game_actions import execute_input_macro, parse_fast_reflex_action
from ..security import classify_command
from ..stop_gate import ControlLockedError
from ..wake import set_clipboard_text
from .schemas import (
    CodexSandboxRequest,
    CommandRequest,
    ConfirmActionRequest,
    ModeSwitchRequest,
    TaskAcknowledgeRequest,
    TaskAnswerRequest,
    TaskCreateRequest,
)
from .state import AuthContext, PilotAppState, _is_https_request


def register_task_routes(app: FastAPI, state: PilotAppState, auth: AuthContext) -> None:
    @app.get("/api/v1/status")
    async def get_status(request: Request) -> dict[str, Any]:
        actor, _ = auth.require_device_or_internal(request, allow_internal=True)
        if not state._cached_wake_apps:
            await state.refresh_caches_once()
        public_tunnel = state.is_public_tunnel(request)
        tunnel_info = state._cached_tunnel or state.tunnel.info()
        agents = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        return {
            "ok": True,
            "version": __version__,
            "actor": actor,
            "device_name": state.cfg.device_name,
            "brain": state.brain.status_snapshot(),
            "launcher": state._cached_launcher,
            "tunnel": tunnel_info,
            "network": tunnel_info.get("endpoints") or state.tunnel.client_endpoints(),
            "notifier": state.notifier.status(),
            "pin_configured": bool(state.cfg.pin_hash),
            "estop_locked": state.stop_gate.is_stopped,
            "generation": state.stop_gate.generation,
            "public_tunnel_mode": public_tunnel,
            "high_risk_blocked": public_tunnel and state.cfg.disable_high_risk_on_public_tunnel,
            "https": _is_https_request(request),
            "deep_links": {
                "rustdesk": f"rustdesk://{state.cfg.rustdesk_id}" if state.cfg.rustdesk_id else "",
                "moonlight": state.cfg.moonlight_host,
            },
            "agents": agents,
            "roles": state.orca.get_roles(agents),
            "session_selection": state.orca.get_selection(actor, agents, default_agent=state.cfg.default_agent),
            "asr_capabilities": state.asr_capabilities_snapshot(),
            "island": state.island_snapshot(),
            "wake_apps": state._cached_wake_apps,
            "active_tasks": state.ledger.list_active_pilot_tasks(),
            "pending_confirms": state.ledger.list_pending_confirms(),
            "apk": state.apk_snapshot(),
            "cloud_update": state.updater.cached_snapshot(),
        }

    @app.get("/api/v1/agents")
    async def list_agents(request: Request) -> dict[str, Any]:
        auth.require_device_or_internal(request, allow_internal=True)
        return {"ok": True, "agents": state.agents.list_agents()}

    @app.get("/api/v1/wake")
    async def list_wake_apps(request: Request) -> dict[str, Any]:
        auth.require_device_or_internal(request, allow_internal=True)
        return {"ok": True, "apps": state.wake.list_apps()}

    @app.post("/api/v1/wake/{app_id}")
    async def wake_app(app_id: str, request: Request) -> dict[str, Any]:
        actor, ip = auth.require_device_or_internal(request, allow_internal=True)
        try:
            gen = state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        try:
            res = await asyncio.to_thread(state.wake.wake, app_id, generation=gen)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if res.get("aborted"):
            raise HTTPException(status_code=423, detail=str(res.get("message") or "操作已被急停拦截"))
        asyncio.create_task(state.refresh_caches_once())
        state.ledger.audit(
            actor=actor,
            action="wake_app",
            target=app_id,
            risk="low",
            outcome=str(res.get("action") or ("ok" if res.get("ok") else "failed")),
            source_ip=ip,
            detail=res,
        )
        state.bus.publish("wake.result", **res)
        return res

    @app.post("/api/v1/codex/sandbox")
    async def set_codex_sandbox(req: CodexSandboxRequest, request: Request) -> JSONResponse:
        actor, ip = auth.require_device_or_internal(request)
        sb = req.sandbox.strip().lower()
        if sb not in ("read-only", "workspace-write", "danger-full-access"):
            raise HTTPException(status_code=400, detail="sandbox 仅支持 read-only / workspace-write / danger-full-access")
        if sb != "danger-full-access":
            state.agents.codex_sandbox = sb
            state.ledger.audit(actor=actor, action="codex_sandbox", target=sb, risk="low", outcome="ok", source_ip=ip)
            return JSONResponse({"ok": True, "sandbox": sb})
        if state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel:
            raise HTTPException(status_code=403, detail="公网穿透模式下默认禁止开启 Codex 全权限模式")
        try:
            gen = state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        cid = "csb_" + uuid.uuid4().hex[:12]
        rec = state.ledger.create_confirm(
            cid,
            kind="codex_sandbox",
            summary="开启 GPT/Codex 全权限操控模式（danger-full-access：允许修改工作区外文件与系统操作）",
            countdown_s=60,
            detail={"sandbox": "danger-full-access"},
            generation=gen,
        )
        state.bus.publish("confirm.required", confirm_id=cid, kind="codex_sandbox", summary=rec["summary"], countdown_s=60, expires_at=rec["expires_at"])
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "confirm_required": True,
                "confirm_id": cid,
                "kind": "codex_sandbox",
                "summary": rec["summary"],
                "pin_required": bool(state.cfg.pin_hash),
                "expires_at": rec["expires_at"],
            },
        )

    @app.post("/api/v1/mode")
    async def switch_mode(req: ModeSwitchRequest, request: Request) -> JSONResponse:
        actor, ip = auth.require_device_or_internal(request)
        target = req.mode.strip().lower()
        if target not in ("dry-run", "guide", "drive"):
            raise HTTPException(status_code=400, detail="mode 仅支持 dry-run / guide / drive")

        if target != "drive":
            try:
                res = await state.brain.set_mode(target, actor=actor, source_ip=ip)
                return JSONResponse({"ok": True, **res})
            except Exception as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        if not state.cfg.allow_drive_mode:
            raise HTTPException(status_code=403, detail="当前配置禁用了 drive 模式")
        if state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel:
            state.ledger.audit(actor=actor, action="mode_drive", target="drive", risk="high", outcome="blocked_public_tunnel", source_ip=ip)
            raise HTTPException(status_code=403, detail="公网穿透模式下默认禁止开启 drive 操控模式")
        try:
            gen = state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc

        cid = "mode_" + uuid.uuid4().hex[:12]
        rec = state.ledger.create_confirm(
            cid,
            kind="mode",
            summary="切换 Freefall 至 Drive 实操模式（允许真实点击/键盘注入，安全门仍保持开启）",
            countdown_s=60,
            detail={"target_mode": "drive"},
            generation=gen,
        )
        state.bus.publish(
            "confirm.required",
            confirm_id=cid,
            kind="mode",
            summary=rec["summary"],
            countdown_s=60,
            expires_at=rec["expires_at"],
        )
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "confirm_required": True,
                "confirm_id": cid,
                "kind": "mode",
                "summary": rec["summary"],
                "pin_required": bool(state.cfg.pin_hash),
                "expires_at": rec["expires_at"],
            },
        )

    @app.post("/api/v1/attachments/frame")
    async def stage_attachment_frame(request: Request) -> dict[str, Any]:
        """Capture & stage a static previewed frame bound to actor + current viewport scope."""
        actor, _ = auth.require_device_or_internal(request)
        if state.brain.viewport_status != "ok":
            raise HTTPException(status_code=409, detail=state.brain.viewport_error or "当前选定窗口不可用，已暂停截图")
        frame = await state.brain.push_single_frame()
        if frame is None:
            raise HTTPException(status_code=409, detail=state.brain.viewport_error or "无法获取当前范围画面（未扩大到整屏）")
        entry = state.stage_preview_frame(actor, frame)
        return {
            "ok": True,
            "frame_token": entry["token"],
            "frame_seq": entry["seq"],
            "viewport_title": entry["viewport_title"],
            "viewport_scope": entry["viewport_scope"],
            "scope_label": entry["scope_label"],
            "expires_at": entry["expires_at"],
            "preview_url": f"/api/v1/attachments/frame/{entry['token']}.jpg",
        }

    @app.get("/api/v1/attachments/frame/{token}.jpg")
    async def get_attachment_preview_jpg(token: str, request: Request) -> Response:
        actor, _ = auth.require_device_or_internal(request)
        entry = state.get_staged_frame(token, actor)
        return Response(
            content=entry["jpeg"],
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store", "X-Frame-Seq": str(entry["seq"])},
        )

    @app.post("/api/v1/tasks")
    async def create_task(req: TaskCreateRequest, request: Request) -> dict[str, Any]:
        actor, ip = auth.require_device_or_internal(request, allow_internal=True)
        # Check idempotent request_id deduplication FIRST before consuming staged frame!
        if req.request_id:
            existing = state.ledger.find_by_request_id(actor, req.request_id)
            if existing is not None:
                return {"ok": True, "task": existing}
        try:
            state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        if not req.text.strip():
            raise HTTPException(status_code=400, detail="任务内容不能为空")

        if req.agent:
            agent = req.agent
        elif req.role:
            agent = ""
        elif actor == "local-launcher":
            agent = "freefall"
        else:
            tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
            sel = state.orca.get_selection(actor, tools, default_agent=state.cfg.default_agent)
            agent = str(sel.get("selected_agent") or "")
            if not agent:
                raise HTTPException(status_code=409, detail="当前电脑未接入可用 AI 助手，请先在工具中心配置或切至手动控屏")
            if not req.requested_model and sel.get("requested_model"):
                req.requested_model = str(sel["requested_model"])
        attachment_jpeg: bytes | None = None
        if req.attach_screenshot:
            attachment_jpeg = state.peek_staged_frame(req.attachment_frame_token, req.attachment_frame_seq, actor)
        try:
            rec = await state.agents.submit(
                agent,
                req.text,
                mode=req.mode,
                provider=req.provider,
                attach_screenshot=req.attach_screenshot,
                attachment_jpeg=attachment_jpeg,
                auto_send=req.auto_send,
                parent_local_id=req.parent_local_id,
                resume_session_id=req.resume_session_id,
                actor=actor,
                source_ip=ip,
                request_id=req.request_id,
                requested_model=req.requested_model,
                role=req.role,
                use_worktree=req.use_worktree,
            )
            if req.attach_screenshot:
                state.discard_staged_frame(req.attachment_frame_token)
            return {"ok": True, "task": rec}
        except ModelUnsupportedError as exc:
            state.telemetry.inc("model_unsupported_blocked")
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/v1/tasks")
    async def list_tasks(request: Request, limit: int = 50) -> dict[str, Any]:
        auth.require_device_or_internal(request, allow_internal=True)
        return {"ok": True, "tasks": state.ledger.list_tasks(limit=limit)}

    @app.get("/api/v1/tasks/{local_id}")
    async def get_task(local_id: int, request: Request) -> dict[str, Any]:
        auth.require_device_or_internal(request, allow_internal=True)
        rec = state.ledger.get_task(local_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="task not found")
        return {"ok": True, "task": rec}

    @app.post("/api/v1/tasks/{local_id}/answer")
    @app.post("/api/v1/tasks/{local_id}/reply")
    async def answer_task(local_id: int, req: TaskAnswerRequest, request: Request) -> dict[str, Any]:
        actor, ip = auth.require_device_or_internal(request)
        if req.request_id:
            existing = state.ledger.find_by_request_id(actor, req.request_id)
            if existing is not None:
                return {"ok": True, "new_local_id": existing["local_id"], "task": existing}
        try:
            state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        if not req.answer.strip():
            raise HTTPException(status_code=400, detail="回复内容不能为空")

        attachment_jpeg: bytes | None = None
        if req.attach_screenshot:
            attachment_jpeg = state.peek_staged_frame(req.attachment_frame_token, req.attachment_frame_seq, actor)
        try:
            new_rec = await state.agents.reply_task(
                local_id,
                req.answer,
                attach_screenshot=req.attach_screenshot,
                attachment_jpeg=attachment_jpeg,
                actor=actor,
                source_ip=ip,
                request_id=req.request_id,
            )
            if req.attach_screenshot:
                state.discard_staged_frame(req.attachment_frame_token)
            return {"ok": True, "new_local_id": new_rec["local_id"], "task": new_rec}
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/v1/tasks/{local_id}/acknowledge")
    async def acknowledge_task(local_id: int, req: TaskAcknowledgeRequest, request: Request) -> dict[str, Any]:
        """Allow user to mark a `stale_unknown` task as manually inspected so future E-Stops confirm cleanly."""
        actor, ip = auth.require_device_or_internal(request)
        try:
            updated = state.ledger.acknowledge_stale_task(
                local_id,
                resolution=req.resolution,
                actor=actor,
                note=req.note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        assert updated is not None
        state.ledger.audit(
            actor=actor,
            action="task_acknowledge",
            target=f"task #{local_id}",
            risk="low",
            outcome=req.resolution,
            source_ip=ip,
            detail={"state": updated["state"], "outcome": updated["outcome"]},
        )
        state.bus.publish(
            "task.acknowledged",
            local_id=updated["local_id"],
            agent=updated.get("agent"),
            state=updated["state"],
            outcome=updated["outcome"],
        )
        return {"ok": True, "task": updated}

    @app.post("/api/v1/stop")
    async def emergency_stop(request: Request) -> JSONResponse:
        actor, ip = auth.require_stop_auth(request)
        res = await state.agents.emergency_stop_all(actor=actor, source_ip=ip)
        status_code = 200 if res.get("stop_status") == "confirmed" else 503
        return JSONResponse(status_code=status_code, content=res)

    @app.post("/api/v1/resume")
    async def resume_control(request: Request) -> dict[str, Any]:
        """Explicitly unlock Emergency Stop lock (requires paired device/admin; NEVER X-Stop-Token)."""
        actor, ip = auth.require_device_or_internal(request)
        if state.agents.codex_sandbox == "danger-full-access":
            state.agents.codex_sandbox = "workspace-write"
        res = await state.brain.resume(actor=actor, source_ip=ip)
        res["codex_sandbox"] = state.agents.codex_sandbox
        state.ledger.audit(actor=actor, action="resume_control", target="pilot", risk="medium", outcome="ok", source_ip=ip, detail=res)
        state.bus.publish("control.resumed", **res)
        return res

    @app.post("/api/v1/reconcile")
    async def reconcile(request: Request) -> dict[str, Any]:
        auth.require_device_or_internal(request, allow_internal=True)
        try:
            res = await state.brain.reconcile_now()
            return {"ok": True, **res}
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/v1/confirms")
    async def list_confirms(request: Request) -> dict[str, Any]:
        auth.require_device_or_internal(request, allow_internal=True)
        return {
            "ok": True,
            "pin_required": bool(state.cfg.pin_hash),
            "confirms": state.ledger.list_pending_confirms(),
        }

    @app.post("/api/v1/confirm/{confirm_id}")
    async def resolve_confirm(confirm_id: str, req: ConfirmActionRequest, request: Request) -> dict[str, Any]:
        actor, ip = auth.require_device_or_internal(request)
        rec = state.ledger.get_confirm(confirm_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="confirm not found")
        if rec["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"确认项已处于 {rec['status']} 状态")
        if time.time() > float(rec["expires_at"]):
            state.ledger.resolve_confirm(confirm_id, "expired", "timeout")
            raise HTTPException(status_code=410, detail="确认已超时过期")

        kind = rec["kind"]
        cur_gen: int | None = None
        if req.approved:
            try:
                cur_gen = state.stop_gate.snapshot()
            except ControlLockedError as exc:
                raise HTTPException(status_code=423, detail=str(exc)) from exc
            if state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel and kind in ("mode", "codex_sandbox", "command"):
                raise HTTPException(status_code=403, detail="公网穿透模式下禁止批准高风险操作")
            auth.verify_pin_if_configured(req.pin, ip)

        if kind == "freefall":
            try:
                updated = await state.brain.reply_freefall_confirm(
                    confirm_id,
                    req.approved,
                    actor=actor,
                    source_ip=ip,
                    expected_generation=cur_gen if req.approved else None,
                )
                return {"ok": True, "confirm": updated}
            except Exception as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        target_status = "approved" if req.approved else "rejected"
        claimed = state.ledger.resolve_confirm(
            confirm_id,
            target_status,
            actor,
            require_unexpired=req.approved,
            expected_generation=cur_gen if req.approved else None,
        )
        if claimed is None:
            raise HTTPException(status_code=409, detail="确认项已被处理、已失效或已过期")

        if kind == "mode":
            if not req.approved:
                state.bus.publish("confirm.resolved", confirm_id=confirm_id, kind="mode", status="rejected")
                return {"ok": True, "confirm": claimed}
            target_mode = str((rec.get("detail") or {}).get("target_mode") or "drive")
            try:
                res = await state.brain.set_mode(target_mode, actor=actor, source_ip=ip)
            except ControlLockedError as exc:
                raise HTTPException(status_code=423, detail=str(exc)) from exc
            except Exception as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            state.bus.publish("confirm.resolved", confirm_id=confirm_id, kind="mode", status="approved")
            return {"ok": True, "confirm": claimed, **res}

        if kind == "codex_sandbox":
            if not req.approved:
                state.bus.publish("confirm.resolved", confirm_id=confirm_id, kind="codex_sandbox", status="rejected")
                return {"ok": True, "confirm": claimed}
            if cur_gen is not None and not state.stop_gate.is_valid(cur_gen):
                raise HTTPException(status_code=423, detail="批准期间触发了急停，权限未提升")
            target_sb = str((rec.get("detail") or {}).get("sandbox") or "danger-full-access")
            state.agents.codex_sandbox = target_sb
            state.ledger.audit(actor=actor, action="codex_sandbox", target=target_sb, risk="high", outcome="approved", source_ip=ip)
            state.bus.publish("confirm.resolved", confirm_id=confirm_id, kind="codex_sandbox", status="approved")
            return {"ok": True, "confirm": claimed, "sandbox": target_sb}

        if kind == "command":
            if not req.approved:
                state.ledger.audit(actor=actor, action="command_confirm", target=rec["summary"], risk="high", outcome="rejected", source_ip=ip)
                state.bus.publish("confirm.resolved", confirm_id=confirm_id, kind="command", status="rejected")
                return {"ok": True, "confirm": claimed}
            if cur_gen is not None and not state.stop_gate.is_valid(cur_gen):
                raise HTTPException(status_code=423, detail="批准期间触发了急停，命令已取消")
            cmd_text = str((rec.get("detail") or {}).get("text") or "")
            result = await state.launcher.execute_command(cmd_text, confirm=True)
            if not result.get("ok") and "不可达" in str(result.get("message") or ""):
                builtin = await asyncio.to_thread(
                    execute_builtin_voice_command,
                    cmd_text,
                    injector=state.executor.injector,
                    stop_gate=state.stop_gate,
                    generation=cur_gen if cur_gen is not None else state.stop_gate.generation,
                    launcher_dir=Path(state.cfg.launcher_dir),
                    set_clipboard_fn=set_clipboard_text,
                    allow_high_risk=True,
                )
                if builtin is not None:
                    result = builtin
            state.ledger.audit(
                actor=actor,
                action="command_exec",
                target=cmd_text,
                risk="high",
                outcome="ok" if result.get("ok") else "failed",
                source_ip=ip,
                detail={"confirm_id": confirm_id, "message": str(result.get("message") or "")[:200]},
            )
            state.bus.publish("confirm.resolved", confirm_id=confirm_id, kind="command", status="approved")
            state.bus.publish("command.result", text=cmd_text, risk="high", result=result)
            return {"ok": True, "confirm": claimed, "result": result}

        raise HTTPException(status_code=400, detail=f"unknown confirm kind: {kind}")

    @app.post("/api/v1/commands")
    async def run_system_command(req: CommandRequest, request: Request) -> JSONResponse:
        actor, ip = auth.require_device_or_internal(request)
        try:
            gen = state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        text = req.text.strip()
        risk = classify_command(text)

        if risk.level == "denied":
            state.ledger.audit(actor=actor, action="command_denied", target=text, risk="denied", outcome=risk.rule, source_ip=ip)
            raise HTTPException(status_code=403, detail=f"命令被安全黑名单拦截（{risk.rule}）")

        if risk.level == "high":
            if state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel:
                state.ledger.audit(actor=actor, action="command_blocked_tunnel", target=text, risk="high", outcome="blocked", source_ip=ip)
                raise HTTPException(status_code=403, detail="公网穿透模式下默认禁用高风险系统命令")
            cid = "cmd_" + uuid.uuid4().hex[:12]
            rec = state.ledger.create_confirm(
                cid,
                kind="command",
                summary=f"高风险系统命令（{risk.rule}）：{text}",
                countdown_s=60,
                detail={"text": text, "rule": risk.rule},
                generation=gen,
            )
            state.bus.publish(
                "confirm.required",
                confirm_id=cid,
                kind="command",
                summary=rec["summary"],
                countdown_s=60,
                expires_at=rec["expires_at"],
            )
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "confirm_required": True,
                    "confirm_id": cid,
                    "kind": "command",
                    "rule": risk.rule,
                    "preview": text,
                    "summary": rec["summary"],
                    "pin_required": bool(state.cfg.pin_hash),
                    "expires_at": rec["expires_at"],
                },
            )

        result: dict[str, Any] | None = None
        reflex = parse_fast_reflex_action(text)
        if reflex is not None:
            m_res = await asyncio.to_thread(
                execute_input_macro,
                reflex["steps"],
                injector=state.executor.injector,
                stop_gate=state.stop_gate,
                generation=gen,
            )
            result = {"ok": bool(m_res.get("ok")), "message": str(m_res.get("summary") or reflex["label"])}
        if result is None:
            d_plan = detect_instant_desktop_action(text, launcher_dir=Path(state.cfg.launcher_dir))
            if d_plan is not None:
                ok_open = await asyncio.to_thread(
                    execute_instant_desktop_action,
                    d_plan,
                    stop_gate=state.stop_gate,
                    generation=gen,
                )
                result = {"ok": ok_open, "message": str(d_plan.get("reply") or f"已打开 {d_plan.get('title', '')}")}
        if result is None:
            builtin = await asyncio.to_thread(
                execute_builtin_voice_command,
                text,
                injector=state.executor.injector,
                stop_gate=state.stop_gate,
                generation=gen,
                launcher_dir=Path(state.cfg.launcher_dir),
                set_clipboard_fn=set_clipboard_text,
                allow_high_risk=False,
            )
            if builtin is not None:
                result = builtin
        if result is None:
            lr = await state.launcher.execute_command(text, confirm=False)
            if lr.get("ok"):
                result = lr
        if result is None and not (state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel):
            tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
            jres = await state.voice_hub.jarvis.process(text, tools=tools)
            if jres.get("ok"):
                result = {"ok": True, "message": str(jres.get("reply") or "已执行")[:120]}
        if result is None:
            result = {"ok": False, "message": f"暂不支持该直控命令：「{text[:30]}」（可切换到 AI 助手执行复杂任务）"}
        state.power.touch()
        state.brain.request_immediate_frame(from_input=True)
        state.ledger.audit(
            actor=actor,
            action="command_exec",
            target=text,
            risk="low",
            outcome="ok" if result.get("ok") else "failed",
            source_ip=ip,
            detail={"message": str(result.get("message") or "")[:200]},
        )
        state.bus.publish("command.result", text=text, risk="low", result=result)
        return JSONResponse({"ok": bool(result.get("ok")), "risk": "low", "result": result})
