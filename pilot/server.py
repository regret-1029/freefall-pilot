"""FastAPI control plane for freefall-pilot."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import secrets
import time
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import qrcode
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .agents import AgentRouter
from .asr import OfflineSenseVoiceWorker
from .brain_client import BrainSupervisor, EventBus
from .config import PilotConfig, save_config
from .launcher_bridge import LauncherBridge
from .ledger import Ledger
from .notifier import Notifier
from .power import PowerKeepAwake
from .security import AuthRateLimiter, classify_command, constant_time_eq, hash_pin, verify_pin
from .stop_gate import ControlLockedError, StopGate
from .tunnel import TunnelManager
from .wake import WakeManager, set_clipboard_text
from .win_input import (
    CommandExecutor,
    get_primary_display_geometry,
    list_visible_windows,
    set_clipboard_files,
)

logger = logging.getLogger("pilot.server")
WEB_DIR = Path(__file__).parent / "web"
APK_PATH = Path(__file__).resolve().parent.parent / "dist" / "freefall-pilot.apk"
COOKIE_NAME = "pilot_session"


def _resolve_apk_path(data_dir: Path | None = None) -> Path | None:
    env_p = os.environ.get("PILOT_APK_PATH", "").strip()
    candidates: list[Path] = []
    if env_p:
        candidates.append(Path(env_p))
    candidates.append(APK_PATH)
    if data_dir is not None:
        candidates.append(data_dir / "freefall-pilot.apk")
    for p in candidates:
        if p.exists() and p.is_file():
            return p
    return None


def _apk_metadata(apk_path: Path | None) -> dict[str, Any]:
    if apk_path is None or not apk_path.exists():
        return {
            "apk_available": False,
            "apk_size_mb": 0,
            "apk_sha256": "",
            "apk_version": "",
            "apk_version_code": None,
            "apk_build_type": "",
            "apk_build_label": "",
        }
    raw = apk_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    meta: dict[str, Any] = {}
    sidecar = apk_path.with_name(apk_path.name + ".json")
    if sidecar.exists():
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8-sig"))
        except Exception:
            meta = {}
    build_type = str(meta.get("build_type") or "debug").lower()
    if build_type == "release":
        build_label = str(meta.get("build_label") or "正式签名发布包 (release)")
    else:
        build_label = str(meta.get("build_label") or "debug 内测包（调试签名，非正式发布签名）")
    return {
        "apk_available": True,
        "apk_size_mb": round(len(raw) / (1024 * 1024), 2),
        "apk_sha256": sha,
        "apk_version": str(meta.get("version_name") or __version__),
        "apk_version_code": meta.get("version_code"),
        "apk_build_type": build_type,
        "apk_build_label": build_label,
    }


class PairRequest(BaseModel):
    invite: str
    device_name: str = "Mobile Browser"
    client: str = "web"  # "web" (HttpOnly cookie only) | "android" (also returns device+stop tokens for native app)


class TouchInputRequest(BaseModel):
    action: str  # click | double | right_click | move | move_rel | click_here | double_here | right_click_here | mouse_down_here | mouse_up_here | scroll | scroll_here | press | type | paste_text
    nx: float | None = None  # normalized 0.0..1.0 X on current viewport
    ny: float | None = None  # normalized 0.0..1.0 Y on current viewport
    dx: int = 0
    dy: int = 0
    keys: list[str] = []
    text: str = ""
    button: str = "left"


class ViewportRequest(BaseModel):
    hwnd: int | None = None
    title: str | None = None
    focus: bool = True
    watch: bool | None = None


class TaskCreateRequest(BaseModel):
    text: str
    agent: str | None = None
    mode: str | None = None
    provider: str | None = None
    attach_screenshot: bool = False
    attachment_frame_token: str | None = None
    attachment_frame_seq: int | None = None
    auto_send: bool = True
    parent_local_id: int | None = None
    resume_session_id: str | None = None
    request_id: str | None = None


class TaskAnswerRequest(BaseModel):
    answer: str
    attach_screenshot: bool = False
    attachment_frame_token: str | None = None
    attachment_frame_seq: int | None = None
    request_id: str | None = None


class TaskAcknowledgeRequest(BaseModel):
    resolution: str = "verified"  # verified | stopped
    note: str = ""


class CodexSandboxRequest(BaseModel):
    sandbox: str


class ConfirmActionRequest(BaseModel):
    approved: bool = True
    pin: str | None = None


class ModeSwitchRequest(BaseModel):
    mode: str


class CommandRequest(BaseModel):
    text: str


class TunnelActionRequest(BaseModel):
    action: str


class SetPinRequest(BaseModel):
    pin: str


class PilotAppState:
    def __init__(
        self,
        cfg: PilotConfig,
        config_path: Path,
        *,
        spawn_brain: bool = True,
        capture_fn: Any = None,
    ) -> None:
        self.cfg = cfg
        self.config_path = config_path
        self.ledger = Ledger(cfg.db_path())
        self.bus = EventBus()
        self.power = PowerKeepAwake(cfg.keep_awake_on_active, cfg.keep_awake_idle_release_s)
        self.tunnel = TunnelManager(cfg)
        self.launcher = LauncherBridge(cfg)
        self.asr = OfflineSenseVoiceWorker(Path(cfg.launcher_dir))
        self.notifier = Notifier(cfg, base_url_provider=self.tunnel.preferred_base_url)
        self.rate_limiter = AuthRateLimiter()
        self.stop_gate = StopGate()
        self.executor = CommandExecutor(
            killswitch=self.stop_gate.killswitch,
            open_app_callback=self.launcher.launch_indexed_app_sync,
        )
        self.wake = WakeManager(Path(cfg.launcher_dir), injector=self.executor.injector, stop_gate=self.stop_gate)
        self.brain = BrainSupervisor(
            cfg,
            self.ledger,
            self.bus,
            power=self.power,
            executor=self.executor,
            notify_callback=self.notifier.send,
            capture_fn=capture_fn,
            spawn_brain=spawn_brain,
            stop_gate=self.stop_gate,
        )
        self.agents = AgentRouter(
            cfg,
            self.ledger,
            self.bus,
            self.brain,
            self.wake,
            self.power,
            notify_callback=self.notifier.send,
            stop_gate=self.stop_gate,
        )
        # Background-refreshed caches so /api/v1/status responds in <20ms instead of blocking 4s
        self._cached_launcher: dict[str, Any] = {"online": False, "url": cfg.launcher_url}
        self._cached_wake_apps: list[dict[str, Any]] = []
        self._cached_tunnel: dict[str, Any] = {}
        self._status_cache_task: asyncio.Task[Any] | None = None
        # B2: Per-device staged previewed screenshot cache (never silently attaches unseen frames!)
        self._staged_frames: dict[str, dict[str, Any]] = {}

    def stage_preview_frame(self, actor: str, frame: Any) -> dict[str, Any]:
        now = time.time()
        # Evict expired or oldest entries
        for k in [k for k, v in self._staged_frames.items() if v["expires_at"] < now]:
            self._staged_frames.pop(k, None)
        while len(self._staged_frames) >= 20:
            oldest = next(iter(self._staged_frames))
            self._staged_frames.pop(oldest, None)
        token = "frm_" + secrets.token_urlsafe(16)
        scope = self.brain.viewport_scope
        scope_label = "整块电脑屏幕" if scope == "full_screen" else f"桌面区域（{self.brain.viewport_title}，遮挡时可能含其他窗口）"
        entry = {
            "token": token,
            "seq": int(frame.seq),
            "jpeg": bytes(frame.jpeg),
            "actor": actor,
            "viewport_hwnd": self.brain.viewport_hwnd,
            "viewport_title": self.brain.viewport_title,
            "viewport_scope": scope,
            "scope_label": scope_label,
            "viewport_version": self.brain.viewport_version,
            "created_at": now,
            "expires_at": now + 120.0,
        }
        self._staged_frames[token] = entry
        return entry

    def get_staged_frame(self, token: str, actor: str) -> dict[str, Any]:
        entry = self._staged_frames.get(token)
        if entry is None:
            raise HTTPException(status_code=409, detail="预览截图已失效或服务已重启，请重新选图")
        if time.time() > float(entry["expires_at"]):
            self._staged_frames.pop(token, None)
            raise HTTPException(status_code=409, detail="预览截图已过期，请重新选图")
        if entry["actor"] != actor:
            raise HTTPException(status_code=403, detail="不能使用其他设备预览的截图")
        if entry["viewport_version"] != self.brain.viewport_version:
            self._staged_frames.pop(token, None)
            raise HTTPException(status_code=409, detail="画面范围已切换，请重新预览截图后再发送")
        if self.brain.viewport_status != "ok":
            raise HTTPException(status_code=409, detail=self.brain.viewport_error or "目标画面当前不可用，已暂停附图")
        return entry

    def peek_staged_frame(self, token: str | None, seq: int | None, actor: str) -> bytes:
        if not token:
            raise HTTPException(status_code=400, detail="附带截图前必须先预览并确认画面帧（请点击「添加当前画面」）")
        entry = self.get_staged_frame(token, actor)
        if seq is not None and int(seq) != int(entry["seq"]):
            raise HTTPException(status_code=409, detail="截图帧序号不匹配，请重新预览后再发送")
        return bytes(entry["jpeg"])

    def discard_staged_frame(self, token: str | None) -> None:
        if token:
            self._staged_frames.pop(token, None)

    def consume_staged_frame(self, token: str | None, seq: int | None, actor: str) -> bytes:
        data = self.peek_staged_frame(token, seq, actor)
        self.discard_staged_frame(token)
        return data

    def clear_staged_frames(self) -> None:
        self._staged_frames.clear()

    async def refresh_caches_once(self) -> None:
        launcher_stat, wake_list, tunnel_info = await asyncio.gather(
            self.launcher.status(),
            asyncio.to_thread(self.wake.list_apps),
            asyncio.to_thread(self.tunnel.info),
        )
        self._cached_launcher = launcher_stat
        self._cached_wake_apps = wake_list
        self._cached_tunnel = tunnel_info

    async def start_status_cache(self) -> None:
        async def _loop() -> None:
            while True:
                try:
                    await self.refresh_caches_once()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass
                await asyncio.sleep(6.0)

        self._status_cache_task = asyncio.create_task(_loop(), name="status-cache-loop")

    async def stop_status_cache(self) -> None:
        if self._status_cache_task is not None:
            self._status_cache_task.cancel()
            try:
                await self._status_cache_task
            except asyncio.CancelledError:
                pass
            self._status_cache_task = None

    def is_public_tunnel(self, request: Request) -> bool:
        if self.cfg.public_tunnel_mode:
            return True
        if self.tunnel.active_public_url is not None:
            # Requests coming through cloudflared include CF-Connecting-IP / X-Forwarded-Host
            if request.headers.get("cf-connecting-ip") or request.headers.get("cf-ray"):
                return True
            fwd_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").lower()
            if "trycloudflare.com" in fwd_host:
                return True
        return False


def _client_ip(request: Request) -> str:
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        return cf_ip.strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _is_loopback_request(request: Request) -> bool:
    if request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for"):
        return False
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


def _is_https_request(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
    return proto == "https"


def create_app(
    cfg: PilotConfig,
    config_path: Path,
    *,
    spawn_brain: bool = True,
    capture_fn: Any = None,
) -> FastAPI:
    state = PilotAppState(cfg, config_path, spawn_brain=spawn_brain, capture_fn=capture_fn)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await state.brain.start()
        await state.start_status_cache()
        try:
            yield
        finally:
            await state.agents.shutdown()
            await state.stop_status_cache()
            state.tunnel.stop()
            await state.asr.close()
            await state.brain.stop()
            state.ledger.close()

    app = FastAPI(title="freefall-pilot", version=__version__, lifespan=lifespan)
    app.state.pilot = state

    # -- Auth Helpers -------------------------------------------------------

    def _check_rate_limit(request: Request) -> str:
        ip = _client_ip(request)
        locked, retry_s = state.rate_limiter.is_locked(ip)
        if locked:
            raise HTTPException(
                status_code=429,
                detail=f"Too many failed attempts; retry in {retry_s}s",
                headers={"Retry-After": str(retry_s)},
            )
        return ip

    def _require_device_or_internal(request: Request, *, allow_internal: bool = False) -> tuple[str, str]:
        """Returns (actor, source_ip) or raises 401/429."""
        ip = _check_rate_limit(request)

        # 1) Loopback internal token (for voice-ai-launcher local dispatch)
        if allow_internal and _is_loopback_request(request):
            internal_hdr = request.headers.get("x-pilot-internal", "")
            if constant_time_eq(internal_hdr, state.cfg.get_internal_token()):
                state.rate_limiter.record_success(ip)
                return "local-launcher", ip

        # 2) Paired device session cookie or header
        raw_tok = request.cookies.get(COOKIE_NAME) or request.headers.get("x-pilot-token", "")
        dev = state.ledger.authenticate_device(raw_tok)
        if dev is not None:
            state.rate_limiter.record_success(ip)
            return f"device:{dev['device_id']}({dev['name']})", ip

        # 3) Loopback convenience ONLY when explicitly passing internal token
        if _is_loopback_request(request):
            internal_hdr = request.headers.get("x-pilot-internal", "")
            if constant_time_eq(internal_hdr, state.cfg.get_internal_token()):
                state.rate_limiter.record_success(ip)
                return "local-admin", ip

        state.rate_limiter.record_failure(ip)
        raise HTTPException(status_code=401, detail="Unauthorized: please pair device via /pair")

    def _require_stop_auth(request: Request) -> tuple[str, str]:
        """Accepts device auth, internal token, OR low-privilege stop-only token."""
        ip = _check_rate_limit(request)
        stop_hdr = request.headers.get("x-stop-token", "")
        if constant_time_eq(stop_hdr, state.cfg.get_stop_token()):
            state.rate_limiter.record_success(ip)
            return "stop-token", ip
        return _require_device_or_internal(request, allow_internal=True)

    def _verify_pin_if_configured(pin: str | None, ip: str) -> None:
        if not state.cfg.pin_hash:
            return
        if not verify_pin(pin or "", state.cfg.pin_salt, state.cfg.pin_hash):
            state.rate_limiter.record_failure(ip)
            raise HTTPException(status_code=403, detail="PIN 校验失败")
        state.rate_limiter.record_success(ip)

    # -- Static & Pages -----------------------------------------------------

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

    @app.get("/pair", response_class=HTMLResponse)
    async def pair_page(request: Request) -> Response:
        if not _is_loopback_request(request):
            raise HTTPException(status_code=403, detail="/pair is only accessible locally on the PC")
        return FileResponse(WEB_DIR / "pair.html", media_type="text/html; charset=utf-8")

    # -- Pairing & Local Admin ----------------------------------------------

    @app.post("/api/v1/invites")
    async def create_invite(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            _require_device_or_internal(request)
        code = secrets.token_urlsafe(18)
        state.ledger.create_invite(code, ttl_s=300)
        base = state.tunnel.preferred_base_url().rstrip("/")
        pair_url = f"{base}/?invite={code}"
        state.ledger.audit(actor="local-pc", action="create_invite", target="qr_invite", source_ip=_client_ip(request))
        return {
            "ok": True,
            "invite": code,
            "expires_in_s": 300,
            "pair_url": pair_url,
            "preferred_base_url": base,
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
        ip = _check_rate_limit(request)
        if not state.ledger.consume_invite(req.invite.strip()):
            state.rate_limiter.record_failure(ip)
            state.ledger.audit(actor="anonymous", action="pair", target="invite", outcome="denied", source_ip=ip)
            raise HTTPException(status_code=403, detail="配对码无效或已过期，请在电脑重新生成二维码")

        state.rate_limiter.record_success(ip)
        device_id = "dev_" + uuid.uuid4().hex[:10]
        raw_token = secrets.token_urlsafe(32)
        dev = state.ledger.register_device(device_id, req.device_name.strip() or "Mobile", raw_token)
        state.ledger.audit(actor=f"device:{device_id}", action="pair", target=dev["name"], outcome="ok", source_ip=ip)

        body: dict[str, Any] = {"ok": True, "device": dev}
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
            "agent_workdir": wd_raw,
            "agent_workdir_valid": wd_valid,
            "warnings": warnings,
            "brain": state.brain.status_snapshot(),
            "tunnel": state.tunnel.info(),
            "notifier": state.notifier.status(),
            "pin_configured": bool(state.cfg.pin_hash),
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

    # -- Core Cockpit API (v4 §5 + real Freefall approval) ------------------

    @app.get("/api/v1/status")
    async def get_status(request: Request) -> dict[str, Any]:
        actor, _ = _require_device_or_internal(request, allow_internal=True)
        if not state._cached_wake_apps:
            await state.refresh_caches_once()
        public_tunnel = state.is_public_tunnel(request)
        return {
            "ok": True,
            "version": __version__,
            "actor": actor,
            "device_name": state.cfg.device_name,
            "brain": state.brain.status_snapshot(),
            "launcher": state._cached_launcher,
            "tunnel": state._cached_tunnel or state.tunnel.info(),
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
            "agents": state.agents.list_agents(wake_apps=state._cached_wake_apps),
            "wake_apps": state._cached_wake_apps,
            "active_tasks": state.ledger.list_active_pilot_tasks(),
            "pending_confirms": state.ledger.list_pending_confirms(),
        }

    @app.get("/api/v1/agents")
    async def list_agents(request: Request) -> dict[str, Any]:
        _require_device_or_internal(request, allow_internal=True)
        return {"ok": True, "agents": state.agents.list_agents()}

    @app.get("/api/v1/wake")
    async def list_wake_apps(request: Request) -> dict[str, Any]:
        _require_device_or_internal(request, allow_internal=True)
        return {"ok": True, "apps": state.wake.list_apps()}

    @app.post("/api/v1/wake/{app_id}")
    async def wake_app(app_id: str, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_internal(request, allow_internal=True)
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
        actor, ip = _require_device_or_internal(request)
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
        actor, ip = _require_device_or_internal(request)
        target = req.mode.strip().lower()
        if target not in ("dry-run", "guide", "drive"):
            raise HTTPException(status_code=400, detail="mode 仅支持 dry-run / guide / drive")

        # Switching down to dry-run / guide is instant and safe
        if target != "drive":
            try:
                res = await state.brain.set_mode(target, actor=actor, source_ip=ip)
                return JSONResponse({"ok": True, **res})
            except Exception as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        # Switching UP to drive requires explicit confirmation (and blocked on public tunnel if configured)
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
        """B2: Capture & stage a static previewed frame bound to actor + current viewport scope."""
        actor, _ = _require_device_or_internal(request)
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
        actor, _ = _require_device_or_internal(request)
        entry = state.get_staged_frame(token, actor)
        return Response(
            content=entry["jpeg"],
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store", "X-Frame-Seq": str(entry["seq"])},
        )

    @app.post("/api/v1/tasks")
    async def create_task(req: TaskCreateRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_internal(request, allow_internal=True)
        # Check idempotent request_id deduplication FIRST so network retries with the same
        # attachment token return the already-accepted task instead of failing with 409!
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

        # Preserve default "freefall" for internal voice-ai-launcher dispatch when agent omitted
        agent = req.agent or ("freefall" if actor == "local-launcher" else state.cfg.default_agent)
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
            )
            if req.attach_screenshot:
                state.discard_staged_frame(req.attachment_frame_token)
            return {"ok": True, "task": rec}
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
        _require_device_or_internal(request, allow_internal=True)
        return {"ok": True, "tasks": state.ledger.list_tasks(limit=limit)}

    @app.get("/api/v1/tasks/{local_id}")
    async def get_task(local_id: int, request: Request) -> dict[str, Any]:
        _require_device_or_internal(request, allow_internal=True)
        rec = state.ledger.get_task(local_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="task not found")
        return {"ok": True, "task": rec}

    @app.post("/api/v1/tasks/{local_id}/answer")
    @app.post("/api/v1/tasks/{local_id}/reply")
    async def answer_task(local_id: int, req: TaskAnswerRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_internal(request)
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
        actor, ip = _require_device_or_internal(request)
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
        actor, ip = _require_stop_auth(request)
        res = await state.agents.emergency_stop_all(actor=actor, source_ip=ip)
        # Return HTTP 503 when external stop is only partial/unconfirmed so legacy clients
        # checking only HTTP 2xx can NEVER misreport full stop confirmation!
        status_code = 200 if res.get("stop_status") == "confirmed" else 503
        return JSONResponse(status_code=status_code, content=res)

    @app.post("/api/v1/resume")
    async def resume_control(request: Request) -> dict[str, Any]:
        """Explicitly unlock Emergency Stop lock (requires paired device/admin; NEVER X-Stop-Token)."""
        actor, ip = _require_device_or_internal(request)
        if state.agents.codex_sandbox == "danger-full-access":
            state.agents.codex_sandbox = "workspace-write"
        res = await state.brain.resume(actor=actor, source_ip=ip)
        res["codex_sandbox"] = state.agents.codex_sandbox
        state.ledger.audit(actor=actor, action="resume_control", target="pilot", risk="medium", outcome="ok", source_ip=ip, detail=res)
        state.bus.publish("control.resumed", **res)
        return res

    @app.post("/api/v1/reconcile")
    async def reconcile(request: Request) -> dict[str, Any]:
        _require_device_or_internal(request, allow_internal=True)
        try:
            res = await state.brain.reconcile_now()
            return {"ok": True, **res}
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    # -- Confirmations (Real Freefall + Pilot High-Risk Commands + Mode) ----

    @app.get("/api/v1/confirms")
    async def list_confirms(request: Request) -> dict[str, Any]:
        _require_device_or_internal(request, allow_internal=True)
        return {
            "ok": True,
            "pin_required": bool(state.cfg.pin_hash),
            "confirms": state.ledger.list_pending_confirms(),
        }

    @app.post("/api/v1/confirm/{confirm_id}")
    async def resolve_confirm(confirm_id: str, req: ConfirmActionRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_internal(request)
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
            _verify_pin_if_configured(req.pin, ip)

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

        # Atomic single-winner claim BEFORE any side effect (prevents dual-approval race & stale generation!)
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

    # -- System Commands & Transcription (voice-ai-launcher bridge) ---------

    @app.post("/api/v1/commands")
    async def run_system_command(req: CommandRequest, request: Request) -> JSONResponse:
        actor, ip = _require_device_or_internal(request)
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

        # Low-risk command executes immediately
        result = await state.launcher.execute_command(text, confirm=False)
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

    @app.get("/api/v1/windows")
    async def list_windows(request: Request) -> dict[str, Any]:
        _require_device_or_internal(request, allow_internal=True)
        wins = await asyncio.to_thread(list_visible_windows)
        return {
            "ok": True,
            "viewport_hwnd": state.brain.viewport_hwnd,
            "viewport_title": state.brain.viewport_title,
            "watch_active": state.brain.watch_active,
            "windows": wins,
        }

    @app.post("/api/v1/viewport")
    async def set_viewport(req: ViewportRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_internal(request)
        res: dict[str, Any] = {
            "hwnd": state.brain.viewport_hwnd,
            "title": state.brain.viewport_title,
            "watch_active": state.brain.watch_active,
        }
        if "hwnd" in req.model_fields_set:
            state.clear_staged_frames()
            allow_focus = bool(req.focus) and (not state.stop_gate.is_stopped)
            vp = await asyncio.to_thread(state.brain.set_viewport, req.hwnd, req.title, focus=allow_focus)
            res.update(vp)
            await state.brain.push_single_frame()
        if req.watch is not None:
            w = state.brain.set_watch(req.watch)
            res.update(w)
        state.ledger.audit(actor=actor, action="viewport", target=str(res.get("title")), risk="low", outcome="ok", source_ip=ip)
        state.bus.publish("viewport.updated", **res)
        return {"ok": True, **res}

    @app.post("/api/v1/upload")
    async def upload_file_to_pc(request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_internal(request)
        try:
            gen = state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        auto_paste = request.headers.get("x-auto-paste", "true").strip().lower() in ("1", "true", "yes")
        if auto_paste and state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel:
            auto_paste = False
        raw = await request.body()
        if not raw:
            raise HTTPException(status_code=400, detail="上传文件不能为空")
        if len(raw) > 30 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="单个文件不能超过 30MB")

        raw_name = urllib.parse.unquote(request.headers.get("x-filename", "upload.bin")).strip()
        safe_name = Path(raw_name).name.replace("..", "_")
        safe_name = "".join(ch if ch not in '<>:"/\\|?*\r\n' else "_" for ch in safe_name) or "upload.bin"

        upload_dir = Path.home() / "Downloads" / "PilotUploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%H%M%S")
        dest = upload_dir / f"{stamp}_{safe_name}"
        await asyncio.to_thread(dest.write_bytes, raw)

        copied = False
        pasted = False
        if state.stop_gate.is_valid(gen):
            copied = await asyncio.to_thread(set_clipboard_files, [dest])
        if copied and auto_paste and state.stop_gate.is_valid(gen):
            await asyncio.sleep(0.08)
            ok_paste, _ = await asyncio.to_thread(
                state.stop_gate.run_if_valid, gen, state.executor.injector.press_combo, ["ctrl", "v"]
            )
            pasted = ok_paste

        state.power.touch()
        state.ledger.audit(
            actor=actor,
            action="upload_file",
            target=f"{safe_name} ({len(raw)}B)",
            risk="low",
            outcome="ok",
            source_ip=ip,
            detail={"path": str(dest), "copied": copied, "pasted": pasted},
        )
        msg = (
            f"已传到电脑并尝试粘贴：{safe_name}"
            if pasted
            else (
                f"急停已拦截自动粘贴，文件已保存到「下载/PilotUploads」：{safe_name}"
                if auto_paste and not state.stop_gate.is_valid(gen)
                else f"已保存到电脑「下载/PilotUploads」并复制：{safe_name}"
            )
        )
        return {"ok": True, "filename": safe_name, "path": str(dest), "copied": copied, "pasted": pasted, "message": msg}

    @app.post("/api/v1/input")
    async def manual_touch_input(req: TouchInputRequest, request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_internal(request)
        try:
            gen = state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        if state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel:
            state.ledger.audit(actor=actor, action="manual_input_blocked", target=req.action, risk="high", outcome="blocked_public_tunnel", source_ip=ip)
            raise HTTPException(status_code=403, detail="公网穿透模式下默认禁用直接键鼠注入（防止绕过安全门）")
        act = req.action.strip().lower()
        inj = state.executor.injector
        frame = state.brain.latest_frame
        if frame is not None and frame.screen_width > 0 and frame.screen_height > 0:
            left, top, sw, sh = frame.screen_left, frame.screen_top, frame.screen_width, frame.screen_height
        else:
            left, top, sw, sh = get_primary_display_geometry()

        if act in ("click", "double", "right_click", "move") and state.brain.viewport_status == "paused_unavailable":
            raise HTTPException(status_code=409, detail=state.brain.viewport_error or "选定窗口已不可用，已暂停点屏")

        def _xy() -> tuple[float, float]:
            if req.nx is None or req.ny is None:
                raise HTTPException(status_code=400, detail="nx and ny required")
            nx = min(1.0, max(0.0, float(req.nx)))
            ny = min(1.0, max(0.0, float(req.ny)))
            return left + nx * max(1, sw - 1), top + ny * max(1, sh - 1)

        async def _commit(fn: Any, *args: Any) -> None:
            ok_run, _ = await asyncio.to_thread(state.stop_gate.run_if_valid, gen, fn, *args)
            if not ok_run:
                raise HTTPException(status_code=423, detail="操作已被急停拦截")

        if act == "click":
            x, y = _xy()
            await _commit(inj.click, x, y, "left", 1)
        elif act == "double":
            x, y = _xy()
            await _commit(inj.click, x, y, "left", 2)
        elif act == "right_click":
            x, y = _xy()
            await _commit(inj.click, x, y, "right", 1)
        elif act == "move":
            x, y = _xy()
            await _commit(inj.move, x, y)
        elif act == "move_rel":
            await _commit(inj.move_rel, int(req.dx), int(req.dy))
        elif act == "click_here":
            btn = req.button if req.button in ("left", "right", "middle") else "left"
            await _commit(inj.click_here, btn, 1)
        elif act == "double_here":
            await _commit(inj.click_here, "left", 2)
        elif act == "right_click_here":
            await _commit(inj.click_here, "right", 1)
        elif act == "mouse_down_here":
            btn = req.button if req.button in ("left", "right", "middle") else "left"
            await _commit(inj.mouse_down_here, btn)
        elif act == "mouse_up_here":
            btn = req.button if req.button in ("left", "right", "middle") else "left"
            await _commit(inj.mouse_up_here, btn)
        elif act == "scroll_here":
            await _commit(inj.scroll_here, int(req.dx), int(req.dy))
        elif act == "scroll":
            x, y = _xy() if (req.nx is not None and req.ny is not None) else (left + sw / 2, top + sh / 2)
            await _commit(inj.scroll, x, y, int(req.dx), int(req.dy))
        elif act == "press":
            if not req.keys:
                raise HTTPException(status_code=400, detail="keys required")
            await _commit(inj.press_combo, [k.lower() for k in req.keys])
        elif act == "type":
            if not req.text or len(req.text) > 500:
                raise HTTPException(status_code=400, detail="text must be 1..500 chars")
            for ch in req.text:
                await _commit(inj.type_unicode_char, ch)
        elif act == "paste_text":
            if not req.text or len(req.text) > 2000:
                raise HTTPException(status_code=400, detail="text must be 1..2000 chars")
            ok_cp = await asyncio.to_thread(set_clipboard_text, req.text)
            if ok_cp:
                await asyncio.sleep(0.05)
                await _commit(inj.press_combo, ["ctrl", "v"])
            else:
                for ch in req.text[:500]:
                    await _commit(inj.type_unicode_char, ch)
        else:
            raise HTTPException(status_code=400, detail=f"unsupported input action: {act}")

        state.power.touch()
        if act != "move_rel":
            state.ledger.audit(actor=actor, action="manual_input", target=act, risk="low", outcome="ok", source_ip=ip)
        return {"ok": True, "action": act}

    @app.post("/api/v1/transcribe")
    async def transcribe_only(request: Request) -> dict[str, Any]:
        actor, ip = _require_device_or_internal(request)
        wav = await request.body()
        if not wav:
            raise HTTPException(status_code=400, detail="Empty WAV audio")
        # 1) Try local voice-ai-launcher if running; 2) fallback to built-in offline SenseVoice worker
        res = await state.launcher.transcribe_wav(wav)
        if not res.get("ok") and state.asr.available():
            msg = str(res.get("message") or "")
            if "不可达" in msg or "尚未升级" in msg or not res.get("text"):
                res = await state.asr.transcribe_wav(wav)
        state.ledger.audit(
            actor=actor,
            action="transcribe",
            target=f"{len(wav)} bytes",
            outcome="ok" if res.get("ok") else "failed",
            source_ip=ip,
            detail={"text": str(res.get("text") or "")[:120]},
        )
        return res

    # -- Screen Stream & SSE Events -----------------------------------------

    @app.get("/api/v1/screen.jpg")
    async def screen_jpg(request: Request) -> Response:
        _require_device_or_internal(request, allow_internal=True)
        state.power.touch()
        if state.brain.viewport_status != "ok":
            raise HTTPException(status_code=409, detail=state.brain.viewport_error or "选定窗口不可用，已暂停画面")
        frame = state.brain.latest_frame or await state.brain.push_single_frame()
        if frame is None:
            status_code = 409 if state.brain.viewport_status != "ok" else 503
            raise HTTPException(status_code=status_code, detail=state.brain.viewport_error or "No screen frame available")
        return Response(
            content=frame.jpeg,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Seq": str(frame.seq),
                "X-Viewport-Scope": state.brain.viewport_scope,
            },
        )

    @app.get("/api/v1/screen.mjpeg")
    async def screen_mjpeg(request: Request) -> StreamingResponse:
        _require_device_or_internal(request)
        lease_id = "mjpeg-" + uuid.uuid4().hex[:8]
        state.power.acquire(lease_id)
        state.brain.active_mjpeg_viewers += 1

        async def _gen():
            last_seq = -1
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    frame = state.brain.latest_frame
                    if frame is not None and frame.seq != last_seq:
                        last_seq = frame.seq
                        head = (
                            f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame.jpeg)}\r\n\r\n"
                        ).encode("ascii")
                        yield head + frame.jpeg + b"\r\n"
                    await asyncio.sleep(0.11)
            finally:
                state.brain.active_mjpeg_viewers = max(0, state.brain.active_mjpeg_viewers - 1)
                state.power.release(lease_id)

        return StreamingResponse(
            _gen(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/v1/events")
    async def sse_events(request: Request) -> StreamingResponse:
        _require_device_or_internal(request)
        last_id_hdr = request.headers.get("last-event-id") or request.query_params.get("last_event_id")
        last_id = int(last_id_hdr) if last_id_hdr and last_id_hdr.isdigit() else None
        backlog, q = state.bus.subscribe(last_id)

        async def _stream():
            try:
                for evt in backlog:
                    yield f"id: {evt['seq']}\nevent: {evt['type']}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        evt = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"id: {evt['seq']}\nevent: {evt['type']}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"
                    except TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                state.bus.unsubscribe(q)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # -- Devices & Audit ----------------------------------------------------

    @app.get("/api/v1/devices")
    async def list_devices(request: Request) -> dict[str, Any]:
        if not _is_loopback_request(request):
            _require_device_or_internal(request)
        return {"ok": True, "devices": state.ledger.list_devices()}

    @app.post("/api/v1/devices/{device_id}/revoke")
    async def revoke_device(device_id: str, request: Request) -> dict[str, Any]:
        actor = "local-pc"
        ip = _client_ip(request)
        if not _is_loopback_request(request):
            actor, ip = _require_device_or_internal(request)
        ok = state.ledger.revoke_device(device_id)
        if not ok:
            raise HTTPException(status_code=404, detail="device not found")
        state.ledger.audit(actor=actor, action="revoke_device", target=device_id, risk="high", outcome="ok", source_ip=ip)
        return {"ok": True, "revoked": device_id}

    @app.get("/api/v1/audit")
    async def get_audit(request: Request, limit: int = 80) -> dict[str, Any]:
        if not _is_loopback_request(request):
            _require_device_or_internal(request)
        return {"ok": True, "entries": state.ledger.list_audit(limit=limit)}

    return app
