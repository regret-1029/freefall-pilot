"""Orca AI Tool Center, role allocation, server-confirmed selection, voice routing, diagnostics, and Desktop Island routes."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from ..orca import resolve_voice_intent
from .schemas import (
    ClientDiagnosticsRequest,
    CustomToolRequest,
    IslandConfigRequest,
    RolesUpdateRequest,
    SelectAgentRequest,
    ToolConfigRequest,
    VoiceResolveRequest,
)
from .state import COOKIE_NAME, AuthContext, PilotAppState, _is_loopback_request


def register_orca_routes(app: FastAPI, state: PilotAppState, auth: AuthContext) -> None:
    def _require_device_or_loopback(request: Request) -> tuple[str, str]:
        # Always honor authenticated device token/cookie FIRST so actor matches /api/v1/status even on loopback/TestClient!
        raw_tok = request.cookies.get(COOKIE_NAME) or request.headers.get("x-pilot-token", "")
        if raw_tok:
            return auth.require_device_or_internal(request, allow_internal=True)
        if _is_loopback_request(request):
            return "local-pc", "127.0.0.1"
        return auth.require_device_or_internal(request, allow_internal=True)

    @app.get("/api/v1/tools")
    async def list_tools(request: Request) -> dict[str, Any]:
        actor, _ = _require_device_or_loopback(request)
        if not state._cached_wake_apps:
            await state.refresh_caches_once()
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        return {
            "ok": True,
            "tools": tools,
            "roles": state.orca.get_roles(tools),
            "selection": state.orca.get_selection(actor, tools, default_agent=state.cfg.default_agent),
            "asr_capabilities": state.asr_capabilities_snapshot(),
            "serialize_same_workdir": state.orca.serialize_same_workdir,
            "has_any_ai": any(bool(t.get("available")) for t in tools),
        }

    @app.post("/api/v1/tools/probe")
    async def probe_tools(request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_loopback(request)
        await state.refresh_caches_once()
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        state.ledger.audit(actor=actor, action="tools_probe", target="orca", risk="low", outcome="ok", source_ip=ip)
        state.bus.publish("tools.updated", count=len(tools))
        return {
            "ok": True,
            "tools": tools,
            "roles": state.orca.get_roles(tools),
            "selection": state.orca.get_selection(actor, tools, default_agent=state.cfg.default_agent),
            "asr_capabilities": state.asr_capabilities_snapshot(),
            "has_any_ai": any(bool(t.get("available")) for t in tools),
        }

    @app.post("/api/v1/tools/{tool_id}/config")
    async def update_tool_config(tool_id: str, req: ToolConfigRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_loopback(request)
        if req.custom_path is not None and not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="修改本机程序安装路径仅限在电脑端操作")
        try:
            ov = state.orca.update_tool_config(
                tool_id,
                enabled=req.enabled,
                custom_path=req.custom_path,
                configured_model=req.configured_model,
                aliases=req.aliases,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        state.ledger.audit(actor=actor, action="tool_config", target=tool_id, risk="low", outcome="ok", source_ip=ip)
        state.bus.publish("tools.updated", tool_id=tool_id)
        return {
            "ok": True,
            "override": ov,
            "tools": tools,
            "roles": state.orca.get_roles(tools),
        }

    @app.post("/api/v1/tools/custom")
    async def add_custom_tool(req: CustomToolRequest, request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="登记本机自定义程序仅限电脑端操作")
        try:
            entry = state.orca.add_custom_tool(
                name=req.name,
                exe_path=req.exe_path,
                tool_id=req.tool_id,
                aliases=req.aliases or None,
                role_desc=req.role_desc,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        state.bus.publish("tools.updated", tool_id=entry["id"])
        return {"ok": True, "tool": entry, "tools": tools}

    @app.delete("/api/v1/tools/custom/{tool_id}")
    async def delete_custom_tool(tool_id: str, request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="删除自定义工具仅限电脑端操作")
        removed = state.orca.remove_custom_tool(tool_id)
        if not removed:
            raise HTTPException(status_code=404, detail="未找到该自定义工具")
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        state.bus.publish("tools.updated", tool_id=tool_id)
        return {"ok": True, "tools": tools}

    @app.get("/api/v1/roles")
    async def get_roles(request: Request) -> dict[str, Any]:
        _require_device_or_loopback(request)
        if not state._cached_wake_apps:
            await state.refresh_caches_once()
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        return {
            "ok": True,
            "roles": state.orca.get_roles(tools),
            "serialize_same_workdir": state.orca.serialize_same_workdir,
        }

    @app.post("/api/v1/roles")
    async def update_roles(req: RolesUpdateRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_loopback(request)
        if not state._cached_wake_apps:
            await state.refresh_caches_once()
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        try:
            roles = state.orca.set_roles(req.roles, tools)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if req.serialize_same_workdir is not None:
            state.orca.set_serialize_same_workdir(req.serialize_same_workdir)
        state.ledger.audit(actor=actor, action="roles_update", target="orca_roles", risk="low", outcome="ok", source_ip=ip)
        state.bus.publish("roles.updated", roles=roles)
        return {
            "ok": True,
            "roles": roles,
            "serialize_same_workdir": state.orca.serialize_same_workdir,
        }

    @app.post("/api/v1/session/select-agent")
    async def select_agent(req: SelectAgentRequest, request: Request) -> JSONResponse:
        t0 = time.perf_counter()
        actor, ip = _require_device_or_loopback(request)
        if not state._cached_wake_apps:
            await state.refresh_caches_once()
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        ok, code, payload = state.orca.select_agent(
            actor,
            req.agent,
            tools=tools,
            requested_model=req.requested_model,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        state.telemetry.record_ms("switch_confirm_ms", elapsed_ms, error=not ok)
        if not ok:
            state.telemetry.inc("agent_switch_rejected")
            return JSONResponse(status_code=code, content=payload)
        sel = payload["selection"]
        state.ledger.audit(
            actor=actor,
            action="select_agent",
            target=sel["selected_agent"],
            risk="low",
            outcome="confirmed",
            source_ip=ip,
            detail={"selection_version": sel["selection_version"], "requested_model": sel.get("requested_model")},
        )
        state.bus.publish(
            "session.agent_selected",
            actor=actor,
            selected_agent=sel["selected_agent"],
            short_name=sel["short_name"],
            selection_version=sel["selection_version"],
            model_label=sel["model_label"],
        )
        return JSONResponse(status_code=200, content={**payload, "elapsed_ms": round(elapsed_ms, 1)})

    @app.post("/api/v1/voice/resolve")
    async def resolve_voice(req: VoiceResolveRequest, request: Request) -> dict[str, Any]:
        actor, _ = _require_device_or_loopback(request)
        if req.voice_state in ("listening", "transcribing", "idle"):
            state.bus.publish("voice.state", state=req.voice_state, actor=actor)
        if not state._cached_wake_apps:
            await state.refresh_caches_once()
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        roles = state.orca.role_map(tools)
        intent = resolve_voice_intent(req.text, tools, roles)
        selection = None
        if req.apply_switch and intent["kind"] == "switch_agent" and intent.get("target_agent"):
            ok, code, payload = state.orca.select_agent(actor, intent["target_agent"], tools=tools)
            if ok:
                selection = payload["selection"]
                state.bus.publish(
                    "session.agent_selected",
                    actor=actor,
                    selected_agent=selection["selected_agent"],
                    short_name=selection["short_name"],
                    selection_version=selection["selection_version"],
                    model_label=selection["model_label"],
                )
            else:
                intent["switch_error"] = payload.get("detail") or f"HTTP {code}"
        return {"ok": True, "intent": intent, "selection": selection}

    @app.get("/api/v1/diagnostics")
    async def get_diagnostics(request: Request) -> dict[str, Any]:
        _require_device_or_loopback(request)
        if not state._cached_wake_apps:
            await state.refresh_caches_once()
        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
        return {
            "ok": True,
            "telemetry": state.telemetry.snapshot(),
            "host_capabilities": {
                "device_name": state.cfg.device_name,
                "has_local_llm_brain": bool(state.brain.connected),
                "has_any_ai": any(bool(t.get("available")) for t in tools),
                "available_ai_count": sum(1 for t in tools if t.get("available")),
                "asr": state.asr_capabilities_snapshot(),
                "island": state.island_snapshot(),
                "active_stream_viewers": len(getattr(state.brain, "_stream_viewers", {})),
            },
        }

    @app.post("/api/v1/diagnostics/client")
    async def post_client_diagnostics(req: ClientDiagnosticsRequest, request: Request) -> dict[str, Any]:
        _require_device_or_loopback(request)
        state.telemetry.ingest_client_metrics(req.model_dump())
        return {"ok": True}

    @app.get("/api/v1/island/state")
    async def get_island_state(request: Request) -> dict[str, Any]:
        _require_device_or_loopback(request)
        return {"ok": True, "island": state.island_snapshot()}

    @app.post("/api/v1/island/config")
    async def update_island_config(req: IslandConfigRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_loopback(request)
        snap = state.configure_island(
            enabled=req.enabled,
            follow_lume=req.follow_lume,
            hide_when_captured=req.hide_when_captured,
            always_show_idle=req.always_show_idle,
            style=req.style,
        )
        state.ledger.audit(actor=actor, action="island_config", target="desktop_island", risk="low", outcome="ok", source_ip=ip)
        return {"ok": True, "island": snap}

    @app.post("/api/v1/island/preview")
    async def preview_island(request: Request) -> dict[str, Any]:
        _require_device_or_loopback(request)
        snap = state.island.trigger_preview()
        return {"ok": True, "island": snap}
