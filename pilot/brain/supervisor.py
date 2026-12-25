"""Freefall Brain process lifecycle, WebSocket owner handshake, and supervisor orchestration."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
import subprocess
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable

import websockets
from websockets.exceptions import ConnectionClosed

from ..config import PilotConfig
from ..ledger import Ledger
from ..power import PowerKeepAwake
from ..stop_gate import StopGate
from ..win_input import CapturedFrame, CommandExecutor, get_primary_display_geometry
from .control import BrainControlMixin
from .event_bus import EventBus, MEDIA_HEADER, OWNER_APP_ROLE, OWNER_BRAIN_ROLE, compute_owner_proof
from .events import BrainEventsMixin
from .viewport import ViewportCaptureMixin

logger = logging.getLogger("pilot.brain")


class BrainSupervisor(ViewportCaptureMixin, BrainEventsMixin, BrainControlMixin):
    """Owns the freefall-brain subprocess, WebSocket session, frame feeder, and control channel."""

    def __init__(
        self,
        cfg: PilotConfig,
        ledger: Ledger,
        bus: EventBus,
        *,
        power: PowerKeepAwake | None = None,
        executor: CommandExecutor | None = None,
        notify_callback: Callable[[str, str, dict[str, Any]], Awaitable[None]] | None = None,
        capture_fn: Callable[[int], CapturedFrame] | None = None,
        spawn_brain: bool = True,
        stop_gate: StopGate | None = None,
        telemetry: Any = None,
    ) -> None:
        self.cfg = cfg
        self.ledger = ledger
        self.bus = bus
        self.power = power or PowerKeepAwake(cfg.keep_awake_on_active, cfg.keep_awake_idle_release_s)
        self.stop_gate = stop_gate or StopGate()
        self.killswitch = self.stop_gate.killswitch
        self.executor = executor or CommandExecutor(
            killswitch=self.killswitch,
            stop_gate=self.stop_gate,
            live_check=lambda: self.drive_consent and self.mode == "drive",
        )
        self.executor.stop_gate = self.stop_gate
        self.executor.killswitch = self.killswitch
        if self.executor.live_check is None:
            self.executor.live_check = lambda: self.drive_consent and self.mode == "drive"
        self.notify_callback = notify_callback
        self.spawn_brain = spawn_brain
        self._capture_fn = capture_fn or self._default_capture
        self._uses_default_capture = capture_fn is None
        self.telemetry = telemetry

        self._owner_token = secrets.token_hex(32)
        self._proc: subprocess.Popen[bytes] | None = None
        self._ws: Any = None
        self._ws_send_lock = asyncio.Lock()

        self._running = False
        self._bg_tasks: list[asyncio.Task[Any]] = []
        self._connected_event = asyncio.Event()

        # Runtime state
        self.connected = False
        self.brain_session_id: str | None = None
        self.provider: str | None = cfg.provider_override
        self.decider: str | None = cfg.decider_override
        self.mode: str = cfg.default_mode if cfg.default_mode in ("dry-run", "guide") else "dry-run"
        self.drive_consent: bool = False
        self.label: str = "Starting"
        self.last_error: str | None = None
        self.last_said: str = ""
        self._frame_seq = 0
        self._latest_frame: CapturedFrame | None = None
        self._frames_by_seq: dict[int, CapturedFrame] = {}
        self._frame_order: deque[int] = deque(maxlen=12)
        self._pending_confirm_ids: set[str] = set()
        self._last_dispatched_local_id: int | None = None

        # Viewport targeting, adaptive FPS & "Watch Window" change detector
        self._viewport_lock = threading.RLock()
        self.viewport_hwnd: int | None = None
        self.viewport_title: str = "整块电脑屏幕"
        self.viewport_scope: str = "full_screen"  # full_screen | desktop_region
        self.viewport_status: str = "ok"  # ok | paused_unavailable
        self.viewport_error: str | None = None
        self.viewport_version: int = 1
        self.stream_quality: str = "auto"  # auto | turbo | smooth | hd | native
        self.active_mjpeg_viewers: int = 0
        self._stream_viewers: dict[str, dict[str, Any]] = {}
        self._latest_raw: tuple[int, int, Any] | None = None  # (seq, viewport_version, RawScreenCapture)
        self._encoded_cache: dict[tuple[int, str], CapturedFrame] = {}
        self._last_input_ts: float = 0.0
        self._frame_event: asyncio.Event | None = None
        self._capture_wakeup: asyncio.Event | None = None
        self._last_brain_frame_ts: float = 0.0
        self.watch_active: bool = False
        self._watch_prev_thumb: bytes | None = None
        self._watch_saw_motion: bool = False
        self._watch_last_motion_ts: float = 0.0
        self._watch_last_check_ts: float = 0.0

    def _control_file(self) -> Path:
        return Path.home() / ".freefall" / f"control-{self.cfg.brain_port}.json"

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "brain_port": self.cfg.brain_port,
            "brain_pid": self._proc.pid if self._proc and self._proc.poll() is None else None,
            "brain_session_id": self.brain_session_id,
            "mode": self.mode,
            "drive_consent": self.drive_consent,
            "enforce_confirmations": self.cfg.enforce_confirmations,
            "provider": self.provider,
            "decider": self.decider,
            "label": self.label,
            "frame_seq": self._frame_seq,
            "last_error": self.last_error,
            "keep_awake": self.power.is_active,
            "pending_confirms": len(self.ledger.list_pending_confirms()),
            "viewport_hwnd": self.viewport_hwnd,
            "viewport_title": self.viewport_title,
            "viewport_scope": self.viewport_scope,
            "viewport_status": self.viewport_status,
            "viewport_error": self.viewport_error,
            "viewport_version": self.viewport_version,
            "stream_quality": self.stream_quality,
            "watch_active": self.watch_active,
        }

    # -- Lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._bg_tasks = [
            asyncio.create_task(self._connection_loop(), name="brain-ws-loop"),
            asyncio.create_task(self._frame_loop(), name="brain-frame-loop"),
            asyncio.create_task(self._reconcile_loop(), name="brain-reconcile-loop"),
        ]

    async def stop(self) -> None:
        self._running = False
        self.killswitch.trip()
        self.executor.release_all()
        for t in self._bg_tasks:
            t.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()
        await self._close_ws()
        self._terminate_brain_process()
        self.power.close()

    async def wait_connected(self, timeout: float = 20.0) -> bool:
        try:
            await asyncio.wait_for(self._connected_event.wait(), timeout=timeout)
            return True
        except TimeoutError:
            return False

    def _ensure_brain_process(self) -> None:
        if not self.spawn_brain:
            return
        if self._proc is not None and self._proc.poll() is None:
            return
        ff_py = self.cfg.freefall_python()
        if not ff_py.exists():
            raise FileNotFoundError(f"Freefall bundled python not found: {ff_py}")

        self._owner_token = secrets.token_hex(32)
        env = os.environ.copy()
        env["FREEFALL_OWNER_TOKEN"] = self._owner_token
        env["FREEFALL_PORT"] = str(self.cfg.brain_port)

        cmd = [
            str(ff_py),
            "-I",
            "-B",
            "-m",
            "freefall.cli",
            "serve",
            "--port",
            str(self.cfg.brain_port),
            "--only-named-hosted",
        ]
        if self.cfg.provider_override:
            cmd.extend(["--provider", self.cfg.provider_override])
        if self.cfg.decider_override:
            cmd.extend(["--decider", self.cfg.decider_override])

        log_path = self.cfg.resolved_data_dir() / "brain.log"
        with open(log_path, "ab") as log_f:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._proc = subprocess.Popen(
                cmd,
                env=env,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
        logger.info("Spawned freefall-brain PID=%s on port %s", self._proc.pid, self.cfg.brain_port)

    def _terminate_brain_process(self) -> bool:
        proc = self._proc
        self._proc = None
        if proc is None:
            return False
        if proc.poll() is not None:
            return False
        pid = proc.pid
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
                proc.kill()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.5)
            except Exception:
                pass
        # NEVER lie about process termination: confirm exit via poll() is not None!
        return proc.poll() is not None

    async def _close_ws(self) -> None:
        ws = self._ws
        self._ws = None
        was_connected = self.connected
        self.connected = False
        self._connected_event.clear()
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        if was_connected:
            self.bus.publish("freefall.down", reason="websocket disconnected")

    async def _ws_send_json(self, msg_type: str, **data: Any) -> None:
        ws = self._ws
        if ws is None:
            raise RuntimeError("brain websocket not connected")
        payload = json.dumps({"type": msg_type, "data": data}, ensure_ascii=False)
        async with self._ws_send_lock:
            await ws.send(payload)

    async def _ws_send_frame(self, frame: CapturedFrame) -> None:
        ws = self._ws
        if ws is None:
            return
        header = MEDIA_HEADER.pack(1, frame.ts, frame.seq)
        meta = json.dumps(
            {
                "type": "media.frame.meta",
                "data": {
                    "seq": frame.seq,
                    "display": frame.display_id,
                    "scale": 1.0,
                    "captured": frame.ts,
                },
            }
        )
        async with self._ws_send_lock:
            await ws.send(header + frame.jpeg)
            await ws.send(meta)

    async def _connection_loop(self) -> None:
        backoff = 0.5
        while self._running:
            try:
                self._ensure_brain_process()
                url = f"ws://127.0.0.1:{self.cfg.brain_port}/v1/session"
                async with websockets.connect(url, max_size=16 << 20, open_timeout=5) as ws:
                    self._ws = ws
                    await self._handshake(ws)
                    backoff = 0.5
                    await self.push_single_frame()
                    async for raw in ws:
                        if isinstance(raw, str):
                            await self._handle_brain_event(json.loads(raw))
            except asyncio.CancelledError:
                raise
            except (OSError, ConnectionClosed, TimeoutError, RuntimeError, ValueError) as exc:
                self.last_error = str(exc)
                logger.warning("Brain connection lost/retry (%s): %s", backoff, exc)
                stale_list = self.ledger.mark_active_tasks_stale(f"brain disconnected: {exc}")
                for st in stale_list:
                    self.bus.publish(
                        "task.stale",
                        local_id=st["local_id"],
                        freefall_id=st["freefall_id"],
                        source=st["source"],
                        text=st["text"],
                        stale_reason=st["stale_reason"],
                    )
                    await self._emit_notify(
                        "任务状态未知",
                        f"连接中断：{st['text'][:80]}，请查看屏幕后决定是否重派",
                        {"local_id": st["local_id"], "kind": "stale"},
                    )
                await self._close_ws()
                await asyncio.sleep(backoff)
                backoff = min(5.0, backoff * 1.5)
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("Unexpected error in brain connection loop")
                await self._close_ws()
                await asyncio.sleep(2.0)

    async def _handshake(self, ws: Any) -> None:
        nonce = secrets.token_hex(24)
        left, top, sw, sh = get_primary_display_geometry()
        modes = ["dry-run", "guide"]
        if self.cfg.allow_drive_mode:
            modes.append("drive")
        start_mode = self.mode if self.mode in ("dry-run", "guide") else "dry-run"
        self.mode = start_mode
        self.drive_consent = False

        create_data: dict[str, Any] = {
            "modes": modes,
            "mode": start_mode,
            "drive_consent": False,
            "confirmations": bool(self.cfg.enforce_confirmations),
            "platform": "windows",
            "capture": "screen",
            "displays": [
                {
                    "id": 1,
                    "x": left,
                    "y": top,
                    "width": sw,
                    "height": sh,
                    "scale": 1.0,
                }
            ],
            "capabilities": [],
        }
        if self.spawn_brain:
            create_data["owner_nonce"] = nonce
            create_data["owner_proof"] = compute_owner_proof(self._owner_token, OWNER_APP_ROLE, nonce)

        await ws.send(json.dumps({"type": "session.create", "data": create_data}))
        raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
        msg = json.loads(raw)
        if msg.get("type") != "session.created":
            raise RuntimeError(f"Expected session.created, got {msg.get('type')}")
        data = msg.get("data", {})
        if self.spawn_brain:
            expected_brain = compute_owner_proof(self._owner_token, OWNER_BRAIN_ROLE, nonce)
            got_brain = str(data.get("owner_proof") or "")
            if not hmac.compare_digest(expected_brain, got_brain):
                raise RuntimeError("Brain owner_proof mismatch — refusing untrusted brain")

        self.brain_session_id = str(data.get("session") or "")
        self.provider = str(data.get("provider") or self.provider or "")
        self.decider = str(data.get("decider") or self.decider or "")
        self.connected = True
        self.last_error = None
        self._connected_event.set()
        self.bus.publish(
            "freefall.up",
            brain_session_id=self.brain_session_id,
            provider=self.provider,
            decider=self.decider,
            mode=self.mode,
        )
        logger.info("Brain session established: %s (provider=%s, mode=%s)", self.brain_session_id, self.provider, self.mode)

    async def _reconcile_loop(self) -> None:
        while self._running:
            await asyncio.sleep(10.0)
            if not self.connected:
                continue
            try:
                await self.reconcile_now()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Reconcile skipped: %s", exc)

    async def _emit_notify(self, title: str, message: str, meta: dict[str, Any]) -> None:
        if self.notify_callback:
            try:
                await self.notify_callback(title, message, meta)
            except Exception as exc:
                logger.debug("Notify callback failed: %s", exc)
