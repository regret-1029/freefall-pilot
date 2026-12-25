"""Shared application runtime state, staged preview cache, APK provenance, and auth helpers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request

from .. import __version__
from ..agents import AgentRouter
from ..asr import OfflineSenseVoiceWorker
from ..brain_client import BrainSupervisor, EventBus
from ..config import PilotConfig, save_config
from ..discovery import LanDiscoveryResponder
from ..island import DesktopIslandController
from ..launcher_bridge import LauncherBridge
from ..ledger import Ledger
from ..mic_recorder import LocalMicRecorder
from ..notifier import Notifier
from ..orca import OrcaToolRegistry
from ..power import PowerKeepAwake
from ..security import AuthRateLimiter, constant_time_eq, verify_pin
from ..stop_gate import StopGate
from ..telemetry import PilotTelemetry
from ..tunnel import TunnelManager
from ..updater import CloudUpdater
from ..voice_hub import DesktopVoiceHub
from ..wake import WakeManager
from ..win_input import CommandExecutor

def _resolve_web_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "pilot" / "web"
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent.parent / "web"


WEB_DIR = _resolve_web_dir()
DEFAULT_APK_PATH = Path(__file__).resolve().parent.parent.parent / "dist" / "freefall-pilot.apk"
COOKIE_NAME = "pilot_session"


def _peek_apk_version_code(apk_path: Path) -> int:
    sidecar = apk_path.with_name(apk_path.name + ".json")
    if not sidecar.exists():
        return 0
    try:
        meta = json.loads(sidecar.read_text(encoding="utf-8-sig"))
        return int(meta.get("version_code") or 0)
    except Exception:
        return 0


def _resolve_apk_path(data_dir: Path | None = None) -> Path | None:
    env_p = os.environ.get("PILOT_APK_PATH", "").strip()
    if env_p:
        p = Path(env_p)
        return p if (p.exists() and p.is_file()) else None
    srv_mod = sys.modules.get("pilot.server")
    apk_path = getattr(srv_mod, "APK_PATH", DEFAULT_APK_PATH) if srv_mod else DEFAULT_APK_PATH
    candidates: list[Path] = [apk_path]
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "freefall-pilot.apk")
        candidates.append(exe_dir / "dist" / "freefall-pilot.apk")
    if data_dir is not None:
        candidates.append(data_dir / "updates" / "freefall-pilot.apk")
        candidates.append(data_dir / "freefall-pilot.apk")
    existing: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        if p.exists() and p.is_file():
            key = str(p.resolve()).lower()
            if key not in seen:
                seen.add(key)
                existing.append(p)
    if not existing:
        return None
    # Pick whichever APK has the highest version_code (so cloud-synced APKs override older bundled APKs!)
    best = existing[0]
    best_code = _peek_apk_version_code(best)
    for cand in existing[1:]:
        code = _peek_apk_version_code(cand)
        if code > best_code:
            best = cand
            best_code = code
    return best


_APK_META_CACHE: dict[tuple[str, int, int, int], dict[str, Any]] = {}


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
    st = apk_path.stat()
    sidecar = apk_path.with_name(apk_path.name + ".json")
    sidecar_mtime = sidecar.stat().st_mtime_ns if sidecar.exists() else 0
    cache_key = (str(apk_path), st.st_mtime_ns, st.st_size, sidecar_mtime)
    cached = _APK_META_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)

    raw = apk_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    meta: dict[str, Any] = {}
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
    result = {
        "apk_available": True,
        "apk_size_mb": round(len(raw) / (1024 * 1024), 2),
        "apk_sha256": sha,
        "apk_version": str(meta.get("version_name") or meta.get("version") or __version__),
        "apk_version_code": meta.get("version_code"),
        "apk_build_type": build_type,
        "apk_build_label": build_label,
    }
    if len(_APK_META_CACHE) > 8:
        _APK_META_CACHE.clear()
    _APK_META_CACHE[cache_key] = result
    return dict(result)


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
        self.telemetry = PilotTelemetry()
        self.orca = OrcaToolRegistry(cfg.resolved_data_dir())
        self.island = DesktopIslandController(
            enabled=bool(getattr(cfg, "island_enabled", False)),
            follow_lume=bool(getattr(cfg, "island_follow_lume", True)),
            hide_when_captured=bool(getattr(cfg, "island_hide_when_captured", True)),
            always_show_idle=bool(getattr(cfg, "island_always_show_idle", True)),
            style=str(getattr(cfg, "island_style", "notch") or "notch"),
        )
        self.bus.add_listener(self.island.on_event)
        self.power = PowerKeepAwake(cfg.keep_awake_on_active, cfg.keep_awake_idle_release_s)
        self.tunnel = TunnelManager(cfg)
        self.discovery = LanDiscoveryResponder(
            http_port=cfg.port,
            device_name=cfg.device_name,
            token_hashes_provider=self.ledger.list_active_token_hashes,
            endpoints_provider=self.tunnel.client_endpoints,
            bind_host=cfg.host,
        )
        self.updater = CloudUpdater(cfg, cfg.resolved_data_dir())
        self.launcher = LauncherBridge(cfg)
        self.asr = OfflineSenseVoiceWorker(Path(cfg.launcher_dir))
        self.mic = LocalMicRecorder()
        self.bus.add_listener(lambda ev: self.mic.cancel() if ev.get("type") == "stop.result" else None)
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
            telemetry=self.telemetry,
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
            orca=self.orca,
        )
        self.voice_hub = DesktopVoiceHub(self)
        self._cached_launcher: dict[str, Any] = {"online": False, "url": cfg.launcher_url}
        self._cached_wake_apps: list[dict[str, Any]] = []
        self._cached_tunnel: dict[str, Any] = {}
        self._last_apk_sig: tuple[Any, str] | None = None
        self._status_cache_task: asyncio.Task[Any] | None = None
        # Optional native desktop window bring-to-front callback registered by pilot/tray.py
        self._show_desktop_cb: Any = None
        # Per-device staged previewed screenshot cache (never silently attaches unseen frames)
        self._staged_frames: dict[str, dict[str, Any]] = {}

    def set_show_desktop_callback(self, cb: Any) -> None:
        self._show_desktop_cb = cb

    def request_show_desktop(self) -> bool:
        cb = self._show_desktop_cb
        if callable(cb):
            try:
                cb()
                return True
            except Exception:
                return False
        return False

    def stage_preview_frame(self, actor: str, frame: Any) -> dict[str, Any]:
        now = time.time()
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

    def asr_capabilities_snapshot(self) -> dict[str, Any]:
        """Truthful upfront ASR capability probe so mobile knows before recording which engine is ready."""
        pc_offline = bool(self.asr.available())
        launcher_online = bool((self._cached_launcher or {}).get("online"))
        if pc_offline or launcher_online:
            preferred = "pc_offline"
            label = "本机离线识别"
            hint = "电脑本地离线转写（不上传云端）"
        else:
            preferred = "phone_system"
            label = "手机系统识别（可能联网）"
            hint = "电脑未安装离线语音模型，将使用手机系统识别或直接打字"
        return {
            "pc_offline_asr": pc_offline,
            "launcher_asr": launcher_online,
            "pc_asr_ready": pc_offline or launcher_online,
            "preferred_mode": preferred,
            "label": label,
            "hint": hint,
        }

    def island_snapshot(self) -> dict[str, Any]:
        return self.island.snapshot()

    def configure_island(
        self,
        *,
        enabled: bool | None = None,
        follow_lume: bool | None = None,
        hide_when_captured: bool | None = None,
        always_show_idle: bool | None = None,
        style: str | None = None,
    ) -> dict[str, Any]:
        snap = self.island.configure(
            enabled=enabled,
            follow_lume=follow_lume,
            hide_when_captured=hide_when_captured,
            always_show_idle=always_show_idle,
            style=style,
        )
        if enabled is not None:
            self.cfg.island_enabled = bool(enabled)
        if follow_lume is not None:
            self.cfg.island_follow_lume = bool(follow_lume)
        if hide_when_captured is not None:
            self.cfg.island_hide_when_captured = bool(hide_when_captured)
        if always_show_idle is not None:
            self.cfg.island_always_show_idle = bool(always_show_idle)
        if style is not None:
            self.cfg.island_style = snap["style"]
        save_config(self.cfg, self.config_path)
        return snap

    def island_live_context(self) -> dict[str, Any]:
        """Fast privacy-safe metadata snapshot for the expanded Apple Dynamic Island card."""
        tools = self.agents.list_agents(wake_apps=self._cached_wake_apps)
        avail = [t for t in tools if t.get("available")]
        sel = self.orca.get_selection("local-pc", tools, default_agent=self.cfg.default_agent)
        selected_id = str(sel.get("selected_agent") or "")
        quick = [
            (str(t["id"]), str(t.get("short_name") or t["id"]), str(t["id"]) == selected_id)
            for t in avail[:4]
        ]
        pending = self.ledger.list_pending_confirms()
        return {
            "device_name": self.cfg.device_name,
            "available_ai_count": len(avail),
            "streaming_active": bool(self.brain.active_mjpeg_viewers > 0),
            "pending_confirms": len(pending),
            "quick_agents": quick,
            "wake_active": bool(self.voice_hub.wake.is_running),
            "global_hotkey": self.voice_hub.hotkey.active_hotkey or "Alt+Space",
        }

    def handle_island_action(self, action: str) -> None:
        """Execute a clicked Apple Dynamic Island button safely via loopback FastAPI routes."""
        import urllib.request as _ur

        act = (action or "").strip()
        base = f"http://127.0.0.1:{self.cfg.port}"

        def _post(path: str, payload: dict[str, Any] | None = None) -> None:
            raw = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
            req = _ur.Request(f"{base}{path}", data=raw, headers={"Content-Type": "application/json"}, method="POST")
            with _ur.urlopen(req, timeout=15.0) as _resp:
                _resp.read()

        try:
            if act == "open_desktop":
                if not self.request_show_desktop():
                    _post("/api/v1/desktop/show")
            elif act == "toggle_voice":
                _post("/api/v1/workbench/voice/toggle")
            elif act == "stop_voice":
                _post("/api/v1/workbench/voice/stop", {"cancel": False, "resolve_intent": True, "auto_execute": True})
            elif act == "cancel_voice":
                _post("/api/v1/workbench/voice/stop", {"cancel": True})
            elif act == "stop_tts":
                _post("/api/v1/workbench/voice/speak", {"stop": True})
            elif act == "toggle_wake":
                _post("/api/v1/workbench/voice/config", {"wake_enabled": not bool(self.cfg.voice_wake_enabled)})
            elif act == "estop":
                _post("/api/v1/local-stop")
            elif act == "resume":
                _post("/api/v1/local-resume")
            elif act == "approve_confirm":
                _post("/api/v1/local-confirm", {"approved": True})
            elif act == "reject_confirm":
                _post("/api/v1/local-confirm", {"approved": False})
            elif act.startswith("select_agent:"):
                aid = act.split(":", 1)[1].strip()
                if aid:
                    _post("/api/v1/session/select-agent", {"agent": aid})
        except Exception:
            pass

    def apk_snapshot(self) -> dict[str, Any]:
        apk_file = _resolve_apk_path(self.cfg.resolved_data_dir())
        meta = _apk_metadata(apk_file)
        return {
            "available": bool(meta.get("apk_available")),
            "version": str(meta.get("apk_version") or ""),
            "version_code": int(meta.get("apk_version_code") or 0),
            "size_mb": float(meta.get("apk_size_mb") or 0.0),
            "sha256": str(meta.get("apk_sha256") or ""),
            "build_type": str(meta.get("apk_build_type") or ""),
            "build_label": str(meta.get("apk_build_label") or ""),
            "download_path": "/app.apk",
        }

    def check_and_publish_apk_update(self, *, force: bool = False) -> dict[str, Any]:
        snap = self.apk_snapshot()
        sig = (snap["version_code"], snap["sha256"]) if snap["available"] else None
        changed = sig is not None and (force or (self._last_apk_sig is not None and sig != self._last_apk_sig))
        if sig is not None:
            self._last_apk_sig = sig
        if changed:
            self.bus.publish("apk.updated", **snap)
        return {"published": changed, **snap}

    async def check_cloud_updates_once(self, *, force: bool = False) -> dict[str, Any]:
        info = await self.updater.check_latest(force=force)
        local_snap = self.apk_snapshot()
        sync_res = {"synced": False, "reason": "skipped"}
        if info.get("ok") and info.get("apk"):
            sync_res = await self.updater.sync_cloud_apk_to_local(
                local_version_code=int(local_snap.get("version_code") or 0)
            )
            if sync_res.get("synced"):
                await asyncio.to_thread(self.check_and_publish_apk_update, force=True)
        return {**info, "apk_sync": sync_res}

    async def refresh_caches_once(self) -> None:
        launcher_stat, wake_list, tunnel_info = await asyncio.gather(
            self.launcher.status(),
            asyncio.to_thread(self.wake.list_apps),
            asyncio.to_thread(self.tunnel.info),
        )
        self._cached_launcher = launcher_stat
        self._cached_wake_apps = wake_list
        self._cached_tunnel = tunnel_info
        await asyncio.to_thread(self.check_and_publish_apk_update)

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
            if request.headers.get("cf-connecting-ip") or request.headers.get("cf-ray"):
                return True
            fwd_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").lower()
            if "trycloudflare.com" in fwd_host:
                return True
        return False


class AuthContext:
    """Request authentication, rate-limiting, stop-token, and PIN verification helpers."""

    def __init__(self, state: PilotAppState) -> None:
        self.state = state

    def check_rate_limit(self, request: Request) -> str:
        ip = _client_ip(request)
        locked, retry_s = self.state.rate_limiter.is_locked(ip)
        if locked:
            raise HTTPException(
                status_code=429,
                detail=f"Too many failed attempts; retry in {retry_s}s",
                headers={"Retry-After": str(retry_s)},
            )
        return ip

    def require_device_or_internal(self, request: Request, *, allow_internal: bool = False) -> tuple[str, str]:
        ip = self.check_rate_limit(request)

        if allow_internal and _is_loopback_request(request):
            internal_hdr = request.headers.get("x-pilot-internal", "")
            if constant_time_eq(internal_hdr, self.state.cfg.get_internal_token()):
                self.state.rate_limiter.record_success(ip)
                return "local-launcher", ip

        raw_tok = request.cookies.get(COOKIE_NAME) or request.headers.get("x-pilot-token", "")
        dev = self.state.ledger.authenticate_device(raw_tok)
        if dev is not None:
            self.state.rate_limiter.record_success(ip)
            return f"device:{dev['device_id']}({dev['name']})", ip

        if _is_loopback_request(request):
            internal_hdr = request.headers.get("x-pilot-internal", "")
            if constant_time_eq(internal_hdr, self.state.cfg.get_internal_token()):
                self.state.rate_limiter.record_success(ip)
                return "local-admin", ip

        self.state.rate_limiter.record_failure(ip)
        raise HTTPException(status_code=401, detail="Unauthorized: please pair device via /pair")

    def require_stop_auth(self, request: Request) -> tuple[str, str]:
        ip = self.check_rate_limit(request)
        stop_hdr = request.headers.get("x-stop-token", "")
        if constant_time_eq(stop_hdr, self.state.cfg.get_stop_token()):
            self.state.rate_limiter.record_success(ip)
            return "stop-token", ip
        return self.require_device_or_internal(request, allow_internal=True)

    def verify_pin_if_configured(self, pin: str | None, ip: str) -> None:
        if not self.state.cfg.pin_hash:
            return
        if not verify_pin(pin or "", self.state.cfg.pin_salt, self.state.cfg.pin_hash):
            self.state.rate_limiter.record_failure(ip)
            raise HTTPException(status_code=403, detail="PIN 校验失败")
        self.state.rate_limiter.record_success(ip)
