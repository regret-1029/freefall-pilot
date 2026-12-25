"""Static pages, QR pairing, PIN, tunnel, APK download, device revocation, and audit routes."""

from __future__ import annotations

import asyncio
import io
import secrets
import uuid
from pathlib import Path
from typing import Any

import qrcode
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..config import save_config
from ..security import hash_pin
from .schemas import PairRequest, SetPinRequest, SetWorkdirRequest, TunnelActionRequest
from .state import (
    COOKIE_NAME,
    WEB_DIR,
    AuthContext,
    PilotAppState,
    _apk_metadata,
    _client_ip,
    _is_https_request,
    _is_loopback_request,
    _resolve_apk_path,
)


def register_admin_routes(app: FastAPI, state: PilotAppState, auth: AuthContext) -> None:
    if (WEB_DIR / "styles.css").exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index_page() -> Response:
        idx = WEB_DIR / "index.html"
        if not idx.exists():
            return HTMLResponse("<h1>freefall-pilot</h1><p>Web UI missing.</p>", status_code=500)
        return FileResponse(idx, media_type="text/html; charset=utf-8")

    @app.get("/manifest.webmanifest")
    async def manifest() -> Response:
        return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")

    @app.api_route("/app.apk", methods=["GET", "HEAD"])
    async def download_apk() -> Response:
        apk_file = _resolve_apk_path(state.cfg.resolved_data_dir())
        if apk_file is None:
            raise HTTPException(status_code=404, detail="Android APK 尚未提供；请直接使用手机浏览器扫码打开网页版驾驶舱")
        return FileResponse(
            apk_file,
            media_type="application/vnd.android.package-archive",
            filename="freefall-pilot.apk",
        )

    @app.post("/api/v1/apk/notify")
    async def notify_apk_update(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="APK update broadcast is loopback-only")
        res = await asyncio.to_thread(state.check_and_publish_apk_update, force=True)
        if not res.get("available"):
            raise HTTPException(status_code=404, detail="当前未检测到可推送的 APK 文件")
        state.ledger.audit(
            actor="local-pc",
            action="apk_push_notify",
            target=f"v{res.get('version')} ({res.get('version_code')})",
            risk="low",
            outcome="ok",
            source_ip=_client_ip(request),
        )
        return {"ok": True, **res}

    @app.get("/api/v1/updates")
    async def get_updates_info(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            auth.require_device_or_internal(request)
        return {"ok": True, "cloud": state.updater.cached_snapshot(), "local_apk": state.apk_snapshot()}

    @app.post("/api/v1/updates/check")
    async def check_cloud_updates(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            auth.require_device_or_internal(request)
        res = await state.check_cloud_updates_once(force=True)
        return {"ok": bool(res.get("ok")), "cloud": res, "local_apk": state.apk_snapshot()}

    @app.post("/api/v1/updates/apply-pc")
    async def apply_pc_update(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="PC self-update is loopback-only")
        res = await state.updater.apply_pc_portable_update()
        if res.get("ok") and res.get("restarting"):
            async def _exit_soon() -> None:
                await asyncio.sleep(0.8)
                import os as _os

                _os._exit(0)

            asyncio.create_task(_exit_soon())
        return res

    @app.get("/pair", response_class=HTMLResponse)
    async def pair_page(request: Request) -> Response:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="/pair is only accessible locally on the PC")
        return FileResponse(WEB_DIR / "pair.html", media_type="text/html; charset=utf-8")

    @app.get("/desktop", response_class=HTMLResponse)
    async def desktop_page(request: Request) -> Response:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="/desktop is only accessible locally on the PC")
        desk = WEB_DIR / "desktop.html"
        if desk.exists():
            return FileResponse(desk, media_type="text/html; charset=utf-8")
        return FileResponse(WEB_DIR / "pair.html", media_type="text/html; charset=utf-8")

    @app.post("/api/v1/desktop/show")
    async def show_desktop_window(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="loopback-only")
        shown = state.request_show_desktop()
        return {"ok": True, "shown": shown}

    @app.get("/api/v1/local-tasks")
    async def local_tasks(request: Request, limit: int = 30) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="loopback-only")
        return {
            "ok": True,
            "estop_locked": state.stop_gate.is_stopped,
            "pending_confirms": state.ledger.list_pending_confirms(),
            "tasks": state.ledger.list_tasks(limit=max(1, min(limit, 100))),
        }

    @app.post("/api/v1/local-stop")
    async def local_emergency_stop(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="loopback-only")
        receipt = await state.agents.emergency_stop_all(actor="local-desktop", source_ip=_client_ip(request))
        return {"ok": True, "receipt": receipt}

    @app.post("/api/v1/local-resume")
    async def local_resume_control(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="loopback-only")
        gen = state.stop_gate.resume()
        state.ledger.audit(actor="local-desktop", action="resume_control", target=f"gen={gen}", risk="medium", outcome="ok", source_ip=_client_ip(request))
        state.bus.publish("control.resumed", ok=True, generation=gen, actor="local-desktop")
        return {"ok": True, "estop_locked": state.stop_gate.is_stopped, "generation": gen}

    @app.post("/api/v1/local-confirm")
    async def local_resolve_top_confirm(request: Request) -> dict[str, Any]:
        """Resolve the top pending confirmation from the local PC Dynamic Island (respects PIN guard!)."""
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="loopback-only")
        body = await request.json()
        approved = bool(body.get("approved", False))
        pending = state.ledger.list_pending_confirms()
        if not pending:
            state.bus.publish("confirm.resolved", confirm_id="", kind="none", status="empty")
            return {"ok": True, "resolved": False, "reason": "no_pending"}
        top = pending[0]
        cid = str(top["confirm_id"])
        if approved and state.cfg.pin_hash:
            # Never bypass configured high-risk PIN from one-click island button; prompt user to confirm on phone
            return {"ok": False, "pin_required": True, "confirm_id": cid}
        status_str = "approved" if approved else "rejected"
        claimed = state.ledger.resolve_confirm(cid, status_str, "local-island", require_unexpired=approved)
        if claimed is None:
            return {"ok": False, "resolved": False}
        kind = str(top.get("kind") or "")
        if kind == "freefall":
            try:
                await state.brain.resolve_confirm(cid, approved)
            except Exception:
                pass
        elif kind == "mode" and approved:
            try:
                await state.brain.set_mode(str((top.get("detail") or {}).get("target_mode") or "drive"), actor="local-island", source_ip=_client_ip(request))
            except Exception:
                pass
        elif kind == "codex_sandbox" and approved:
            state.agents.codex_sandbox = str((top.get("detail") or {}).get("sandbox") or "danger-full-access")
        state.ledger.audit(actor="local-island", action="island_confirm", target=cid, risk="high", outcome=status_str, source_ip=_client_ip(request))
        state.bus.publish("confirm.resolved", confirm_id=cid, kind=kind, status=status_str)
        return {"ok": True, "resolved": True, "confirm_id": cid, "status": status_str}

    @app.post("/api/v1/invites")
    async def create_invite(request: Request, mode: str = "auto") -> dict[str, Any]:
        if not _is_loopback_request(request):
            auth.require_device_or_internal(request)
        code = secrets.token_urlsafe(18)
        state.ledger.create_invite(code, ttl_s=300)
        ep = state.tunnel.client_endpoints()
        m = (mode or "auto").strip().lower()
        if m == "lan" and ep.get("lan_url"):
            base = str(ep["lan_url"]).rstrip("/")
        elif m == "vpn" and ep.get("vpn_url"):
            base = str(ep["vpn_url"]).rstrip("/")
        elif m == "public" and ep.get("public_url"):
            base = str(ep["public_url"]).rstrip("/")
        else:
            base = state.tunnel.preferred_base_url().rstrip("/")
        pair_url = f"{base}/?invite={code}"
        state.ledger.audit(actor="local-pc", action="create_invite", target="qr_invite", source_ip=_client_ip(request))
        return {
            "ok": True,
            "invite": code,
            "expires_in_s": 300,
            "pair_url": pair_url,
            "preferred_base_url": base,
            "mode": m,
        }

    @app.get("/api/v1/qr.png")
    async def qr_png(request: Request, data: str = "") -> Response:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="QR endpoint is loopback-only")
        if not data or len(data) > 1024:
            raise HTTPException(status_code=400, detail="invalid QR payload")
        img = qrcode.make(data, box_size=8, border=2)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return Response(content=buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.post("/api/v1/pair")
    async def pair_device(req: PairRequest, request: Request) -> JSONResponse:
        ip = auth.check_rate_limit(request)
        if not state.ledger.consume_invite(req.invite.strip()):
            state.rate_limiter.record_failure(ip)
            state.ledger.audit(actor="anonymous", action="pair", target="invite", outcome="denied", source_ip=ip)
            raise HTTPException(status_code=403, detail="配对码无效或已过期，请在电脑重新生成二维码")

        state.rate_limiter.record_success(ip)
        device_id = "dev_" + uuid.uuid4().hex[:10]
        raw_token = secrets.token_urlsafe(32)
        dev = state.ledger.register_device(device_id, req.device_name.strip() or "Mobile", raw_token)
        state.ledger.audit(actor=f"device:{device_id}", action="pair", target=dev["name"], outcome="ok", source_ip=ip)

        body: dict[str, Any] = {"ok": True, "device": dev, "network": state.tunnel.client_endpoints()}
        if req.client.strip().lower() == "android":
            body["token"] = raw_token
            body["stop_token"] = state.cfg.get_stop_token()
            body["device_name"] = state.cfg.device_name
        resp = JSONResponse(body)
        resp.set_cookie(
            key=COOKIE_NAME,
            value=raw_token,
            httponly=True,
            secure=_is_https_request(request),
            samesite="strict",
            max_age=60 * 60 * 24 * 30,
            path="/",
        )
        return resp

    @app.post("/api/v1/pin")
    async def set_pin(req: SetPinRequest, request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="PIN can only be set locally on the PC")
        cleaned = req.pin.strip()
        if len(cleaned) < 4 or len(cleaned) > 32:
            raise HTTPException(status_code=400, detail="PIN 长度需为 4–32 位")
        salt, h = hash_pin(cleaned)
        state.cfg.pin_salt = salt
        state.cfg.pin_hash = h
        save_config(state.cfg, state.config_path)
        state.ledger.audit(actor="local-pc", action="set_pin", target="pin", risk="high", outcome="ok")
        return {"ok": True, "pin_configured": True}

    @app.post("/api/v1/workdir")
    async def set_workdir(req: SetWorkdirRequest, request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="Workdir can only be set locally on the PC")
        cleaned = req.workdir.strip().strip('"').strip("'")
        if not cleaned:
            state.cfg.agent_workdir = ""
            save_config(state.cfg, state.config_path)
            state.ledger.audit(actor="local-pc", action="set_workdir", target="(cleared)", risk="medium", outcome="ok")
            state.bus.publish("tools.updated", count=0)
            return {"ok": True, "agent_workdir": "", "agent_workdir_valid": False}
        p = Path(cleaned).expanduser()
        if not p.exists() or not p.is_dir():
            raise HTTPException(status_code=400, detail=f"目录不存在：{p}")
        resolved = str(p.resolve())
        state.cfg.agent_workdir = resolved
        save_config(state.cfg, state.config_path)
        state.ledger.audit(actor="local-pc", action="set_workdir", target=resolved, risk="medium", outcome="ok")
        state.bus.publish("tools.updated", count=0)
        return {"ok": True, "agent_workdir": resolved, "agent_workdir_valid": True}

    @app.get("/api/v1/local-info")
    async def local_info(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="loopback-only")
        apk_file = _resolve_apk_path(state.cfg.resolved_data_dir())
        apk_meta = _apk_metadata(apk_file)
        wd_raw = (state.cfg.agent_workdir or "").strip()
        wd_valid = bool(wd_raw) and Path(wd_raw).exists() and Path(wd_raw).is_dir()
        warnings: list[str] = []
        if not wd_valid:
            warnings.append("尚未配置有效的工作目录（agent_workdir）：Codex 任务会拒绝执行；请运行 freefall-pilot set-workdir <你的目录>。")
        if not state.cfg.freefall_python().exists():
            warnings.append("未检测到 Freefall Brain：视觉控屏模式不可用，其他助手与手动遥控不受影响。")
        return {
            "version": __version__,
            "device_name": state.cfg.device_name,
            "port": state.cfg.port,
            "data_dir": str(state.cfg.resolved_data_dir()),
            "agent_workdir": wd_raw,
            "agent_workdir_valid": wd_valid,
            "estop_locked": state.stop_gate.is_stopped,
            "active_viewers": int(state.brain.active_mjpeg_viewers),
            "warnings": warnings,
            "brain": state.brain.status_snapshot(),
            "tunnel": state.tunnel.info(),
            "notifier": state.notifier.status(),
            "pin_configured": bool(state.cfg.pin_hash),
            "cloud_update": state.updater.cached_snapshot(),
            "asr_capabilities": state.asr_capabilities_snapshot(),
            "island": state.island_snapshot(),
            **apk_meta,
            "devices": state.ledger.list_devices(),
        }

    @app.post("/api/v1/tunnel")
    async def control_tunnel(req: TunnelActionRequest, request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="Tunnel control is loopback-only")
        if req.action == "start":
            info = await asyncio.to_thread(state.tunnel.start_cloudflared)
            state.ledger.audit(actor="local-pc", action="tunnel_start", target=str(info.get("url") or ""), risk="medium")
            return {"ok": info["state"] == "running", "tunnel": info}
        if req.action == "stop":
            info = state.tunnel.stop()
            state.ledger.audit(actor="local-pc", action="tunnel_stop", target="cloudflared")
            return {"ok": True, "tunnel": info}
        raise HTTPException(status_code=400, detail="action must be start or stop")

    @app.get("/api/v1/devices")
    async def list_devices(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            auth.require_device_or_internal(request)
        return {"ok": True, "devices": state.ledger.list_devices()}

    @app.post("/api/v1/devices/{device_id}/revoke")
    async def revoke_device(device_id: str, request: Request) -> dict[str, Any]:
        actor = "local-pc"
        ip = _client_ip(request)
        if not _is_loopback_request(request):
            actor, ip = auth.require_device_or_internal(request)
        ok = state.ledger.revoke_device(device_id)
        if not ok:
            raise HTTPException(status_code=404, detail="device not found")
        state.ledger.audit(actor=actor, action="revoke_device", target=device_id, risk="high", outcome="ok", source_ip=ip)
        return {"ok": True, "revoked": device_id}

    @app.get("/api/v1/audit")
    async def get_audit(request: Request, limit: int = 80) -> dict[str, Any]:
        if not _is_loopback_request(request):
            auth.require_device_or_internal(request)
        return {"ok": True, "entries": state.ledger.list_audit(limit=limit)}
