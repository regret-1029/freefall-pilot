"""Freefall Brain supervisor and Owner WebSocket client.

Connects to `freefall serve` on 127.0.0.1:<brain_port>/v1/session using the HMAC
owner handshake (`freefall/server/__init__.py:47-125`), unlocking:
  - Real-time `confirm.request` -> phone approval -> `confirm.reply`
  - Real-time `task.updated`, `say`, `computer.label.updated`, safety events
  - Controlled execution of `computer.commands` (dry-run by default; drive on opt-in)
  - Control-channel reconciliation (`~/.freefall/control-<port>.json`) for `needs_input`
  - Instant multi-layer emergency stop (`KillSwitch` + `release_all` + `nack` + process tree kill)
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import io
import json
import logging
import os
import secrets
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable

from PIL import Image
import websockets
from websockets.exceptions import ConnectionClosed

from .config import PilotConfig
from .ledger import Ledger, PROTECTED_TERMINAL_STATES, normalize_freefall_outcome, utc_now_iso
from .power import PowerKeepAwake
from .stop_gate import ControlLockedError, StopGate
from .win_input import (
    CapturedFrame,
    CommandExecutor,
    KillSwitch,
    capture_screen_jpeg,
    focus_window_by_hwnd,
    get_primary_display_geometry,
)

logger = logging.getLogger("pilot.brain")

# Exact constants from freefall/server/__init__.py & session.py
OWNER_APP_ROLE = b"freefall owner app\n"
OWNER_BRAIN_ROLE = b"freefall owner brain\n"
MEDIA_HEADER = struct.Struct(">BdI")  # kind (1=JPEG), ts (float64), seq (uint32)


def compute_owner_proof(token: str, role: bytes, nonce: str) -> str:
    return hmac.new(token.encode("utf-8"), role + nonce.encode("utf-8"), hashlib.sha256).hexdigest()


class EventBus:
    """In-memory ring buffer + async fan-out for SSE streams (supports Last-Event-ID)."""

    def __init__(self, maxlen: int = 400) -> None:
        self._seq = 0
        self._history: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def publish(self, event_type: str, **payload: Any) -> dict[str, Any]:
        self._seq += 1
        evt = {
            "v": 1,
            "seq": self._seq,
            "ts": utc_now_iso(),
            "type": event_type,
            **payload,
        }
        self._history.append(evt)
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in self._subscribers:
            try:
                q.put_nowait(evt)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)
        return evt

    def subscribe(self, last_event_id: int | None = None) -> tuple[list[dict[str, Any]], asyncio.Queue[dict[str, Any]]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        backlog = [e for e in self._history if last_event_id is not None and e["seq"] > last_event_id]
        return backlog, q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        return list(self._history)[-limit:]


class BrainSupervisor:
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

        # Sharkode-style viewport targeting, adaptive FPS & "Watch Window" change detector
        self._viewport_lock = threading.RLock()
        self.viewport_hwnd: int | None = None
        self.viewport_title: str = "整块电脑屏幕"
        self.viewport_scope: str = "full_screen"  # full_screen | desktop_region
        self.viewport_status: str = "ok"  # ok | paused_unavailable
        self.viewport_error: str | None = None
        self.viewport_version: int = 1
        self.active_mjpeg_viewers: int = 0
        self.watch_active: bool = False
        self._watch_prev_thumb: bytes | None = None
        self._watch_saw_motion: bool = False
        self._watch_last_motion_ts: float = 0.0
        self._watch_last_check_ts: float = 0.0

    def _default_capture(self, seq: int, *, target_hwnd: int | None = None) -> CapturedFrame | None:
        return capture_screen_jpeg(
            seq,
            max_edge=self.cfg.capture_max_edge,
            jpeg_quality=self.cfg.jpeg_quality,
            target_hwnd=target_hwnd,
            draw_cursor=True,
        )

    def _invoke_capture(self, seq: int, target_hwnd: int | None) -> CapturedFrame | None:
        fn = self._capture_fn
        try:
            sig = inspect.signature(fn)
            if "target_hwnd" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                return fn(seq, target_hwnd=target_hwnd)
        except (TypeError, ValueError):
            pass
        return fn(seq)

    def set_viewport(self, hwnd: int | None, title: str | None = None, *, focus: bool = True) -> dict[str, Any]:
        if not hwnd:
            with self._viewport_lock:
                self.viewport_version += 1
                self.viewport_hwnd = None
                self.viewport_title = "整块电脑屏幕"
                self.viewport_scope = "full_screen"
                self.viewport_status = "ok"
                self.viewport_error = None
                self._latest_frame = None
                self._frames_by_seq.clear()
                self._frame_order.clear()
                self._watch_prev_thumb = None
                return {
                    "hwnd": None,
                    "title": self.viewport_title,
                    "scope": self.viewport_scope,
                    "status": self.viewport_status,
                    "viewport_version": self.viewport_version,
                }
        real_title = title or f"窗口 #{hwnd}"
        if focus:
            ok, focused_title = focus_window_by_hwnd(int(hwnd))
            if focused_title:
                real_title = focused_title
            elif not ok:
                # Never silently expand to full screen when user picked a specific window!
                with self._viewport_lock:
                    self.viewport_version += 1
                    self.viewport_hwnd = int(hwnd)
                    self.viewport_title = real_title[:48]
                    self.viewport_scope = "desktop_region"
                    self.viewport_status = "paused_unavailable"
                    self.viewport_error = "目标窗口已关闭或无法恢复，已暂停采集（未扩大到整屏）"
                    self._latest_frame = None
                    self._frames_by_seq.clear()
                    self._frame_order.clear()
                    return {
                        "hwnd": self.viewport_hwnd,
                        "title": self.viewport_title,
                        "scope": self.viewport_scope,
                        "status": self.viewport_status,
                        "error": self.viewport_error,
                        "viewport_version": self.viewport_version,
                    }
        with self._viewport_lock:
            self.viewport_version += 1
            self.viewport_hwnd = int(hwnd)
            self.viewport_title = real_title[:48]
            self.viewport_scope = "desktop_region"
            self.viewport_status = "ok"
            self.viewport_error = None
            self._latest_frame = None
            self._frames_by_seq.clear()
            self._frame_order.clear()
            self._watch_prev_thumb = None
            return {
                "hwnd": self.viewport_hwnd,
                "title": self.viewport_title,
                "scope": self.viewport_scope,
                "status": self.viewport_status,
                "viewport_version": self.viewport_version,
            }

    def set_watch(self, enabled: bool) -> dict[str, Any]:
        self.watch_active = bool(enabled)
        self._watch_prev_thumb = None
        self._watch_saw_motion = False
        self._watch_last_motion_ts = time.monotonic()
        self._watch_last_check_ts = 0.0
        return {"watch_active": self.watch_active, "title": self.viewport_title}

    def _tick_window_watch(self, frame: CapturedFrame, *, now: float | None = None) -> tuple[bool, str]:
        """Lightweight 32x20 luma diff: fires once when watched window stops updating after motion."""
        if not self.watch_active:
            return False, ""
        cur_t = time.monotonic() if now is None else float(now)
        if cur_t - self._watch_last_check_ts < 1.0:
            return False, ""
        self._watch_last_check_ts = cur_t
        try:
            im = Image.open(io.BytesIO(frame.jpeg)).convert("L").resize((32, 20), Image.Resampling.BILINEAR)
            cur = im.tobytes()
        except Exception:
            return False, ""
        prev = self._watch_prev_thumb
        self._watch_prev_thumb = cur
        if prev is None or len(prev) != len(cur):
            return False, ""
        mean_diff = sum(abs(a - b) for a, b in zip(cur, prev)) / float(len(cur))
        if mean_diff > 2.8:
            self._watch_saw_motion = True
            self._watch_last_motion_ts = cur_t
            return False, ""
        if self._watch_saw_motion and (cur_t - self._watch_last_motion_ts) >= 4.0:
            self.watch_active = False
            self._watch_saw_motion = False
            self._watch_prev_thumb = None
            return True, self.viewport_title
        return False, ""

    def _control_file(self) -> Path:
        return Path.home() / ".freefall" / f"control-{self.cfg.brain_port}.json"

    @property
    def latest_frame(self) -> CapturedFrame | None:
        return self._latest_frame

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

        # Fresh owner token per brain process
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
                    # Immediately push an initial frame so brain has geometry + fresh screenshot
                    await self.push_single_frame()
                    async for raw in ws:
                        if isinstance(raw, str):
                            await self._handle_brain_event(json.loads(raw))
            except asyncio.CancelledError:
                raise
            except (OSError, ConnectionClosed, TimeoutError, RuntimeError, ValueError) as exc:
                self.last_error = str(exc)
                logger.warning("Brain connection lost/retry (%s): %s", backoff, exc)
                # Mark any in-flight tasks stale_unknown; NEVER auto-resubmit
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
        nonce = secrets.token_hex(24)  # 48 alnum chars, satisfies 32..128
        left, top, sw, sh = get_primary_display_geometry()
        modes = ["dry-run", "guide"]
        if self.cfg.allow_drive_mode:
            modes.append("drive")
        # Always start safely in dry-run (or guide); drive requires explicit consent toggle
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
        # NEVER auto-reset StopGate / KillSwitch on reconnect — explicit user resume required!
        self._connected_event.set()
        self.bus.publish(
            "freefall.up",
            brain_session_id=self.brain_session_id,
            provider=self.provider,
            decider=self.decider,
            mode=self.mode,
        )
        logger.info("Brain session established: %s (provider=%s, mode=%s)", self.brain_session_id, self.provider, self.mode)

    async def push_single_frame(self) -> CapturedFrame | None:
        with self._viewport_lock:
            self._frame_seq += 1
            seq = self._frame_seq
            snap_version = self.viewport_version
            snap_hwnd = self.viewport_hwnd
        frame = await asyncio.to_thread(self._invoke_capture, seq, snap_hwnd)
        became_paused = False
        paused_payload: dict[str, Any] = {}
        with self._viewport_lock:
            # Discard stale frame if viewport changed while capture was in flight!
            if snap_version != self.viewport_version:
                return None
            if frame is None:
                if self.viewport_hwnd is not None:
                    prev_status = self.viewport_status
                    self.viewport_status = "paused_unavailable"
                    self.viewport_error = "目标窗口已最小化、关闭或不可见，已暂停该范围画面采集（不会自动扩大到整屏）"
                    self._latest_frame = None
                    if prev_status != "paused_unavailable":
                        became_paused = True
                        paused_payload = {
                            "hwnd": self.viewport_hwnd,
                            "title": self.viewport_title,
                            "scope": self.viewport_scope,
                            "status": self.viewport_status,
                            "error": self.viewport_error,
                            "viewport_version": self.viewport_version,
                        }
                if became_paused:
                    self.bus.publish("viewport.updated", **paused_payload)
                return None
            # Discard out-of-order older frame if a newer frame already committed!
            if self._latest_frame is not None and seq < self._latest_frame.seq:
                return None
            self.viewport_status = "ok"
            self.viewport_error = None
            self._latest_frame = frame
            self._frames_by_seq[seq] = frame
            self._frame_order.append(seq)
            while len(self._frames_by_seq) > 12 and self._frame_order:
                old = self._frame_order.popleft()
                if old != seq:
                    self._frames_by_seq.pop(old, None)
        if self.connected and self._ws is not None:
            try:
                await self._ws_send_frame(frame)
            except Exception:
                pass
        if self.watch_active:
            ready, title = self._tick_window_watch(frame)
            if ready:
                msg = f"「{title}」画面暂时稳定，点开查看（不代表任务已完成）"
                self.bus.publish("window.ready", title=title, message=msg)
                await self._emit_notify(f"{title} · 画面暂时稳定", msg, {"kind": "window_ready"})
        return frame

    async def _frame_loop(self) -> None:
        base_interval = max(0.15, 1.0 / max(0.5, self.cfg.capture_fps))
        while self._running:
            try:
                await self.push_single_frame()
                self.power.tick_idle_check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Frame capture error: %s", exc)
            # Adaptive FPS: crisp ~8 FPS while a phone is streaming, idle 1.2s when nobody is watching
            if self.active_mjpeg_viewers > 0:
                await asyncio.sleep(0.12)
            elif self.watch_active:
                await asyncio.sleep(0.8)
            else:
                await asyncio.sleep(max(base_interval, 1.0))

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

    # -- Control Channel (authoritative MCP-parity RPC) ---------------------

    async def control_call(self, op: str, **args: Any) -> Any:
        """Call freefall-brain's loopback TCP control server directly."""
        ep_path = self._control_file()
        if not ep_path.exists():
            raise RuntimeError(f"Brain control endpoint missing: {ep_path}")
        ep = json.loads(ep_path.read_text(encoding="utf-8"))
        port = int(ep["port"])
        token = str(ep["token"])
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port, limit=16 << 20),
            timeout=5.0,
        )
        try:
            req = {"op": op, "token": token, **args}
            writer.write(json.dumps(req).encode("utf-8") + b"\n")
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), timeout=15.0)
            if not raw:
                raise RuntimeError("Empty control response")
            resp = json.loads(raw.decode("utf-8"))
        finally:
            writer.close()
        if resp.get("offline"):
            raise RuntimeError("Brain has no active client session")
        if "error" in resp:
            raise ValueError(resp["error"])
        return resp.get("value")

    async def reconcile_now(self) -> dict[str, Any]:
        brain_tasks = await self.control_call("tasks")
        if not isinstance(brain_tasks, list):
            return {"active_diff": 0, "stale_marked": [], "external_added": [], "updated": []}
        res = self.ledger.reconcile_brain_tasks(brain_tasks)
        for ext in res["external_added"]:
            self.bus.publish(
                "task.external",
                local_id=ext["local_id"],
                freefall_id=ext["freefall_id"],
                source="external",
                text=ext["text"],
                state=ext["state"],
            )
        for st in res["stale_marked"]:
            self.bus.publish(
                "task.stale",
                local_id=st["local_id"],
                freefall_id=st["freefall_id"],
                source="pilot",
                text=st["text"],
                stale_reason=st["stale_reason"],
            )
        return res

    # -- Brain Event Handlers -----------------------------------------------

    async def _handle_brain_event(self, event: dict[str, Any]) -> None:
        etype = str(event.get("type") or "")
        d = event.get("data") or {}

        if etype == "computer.label.updated":
            self.label = str(d.get("label") or "")
            self.bus.publish("brain.label", label=self.label)

        elif etype == "say":
            text = str(d.get("text") or "").strip()
            if text:
                self.last_said = text
                active = self.ledger.list_active_pilot_tasks()
                local_id = active[-1]["local_id"] if active else self._last_dispatched_local_id
                if local_id is not None:
                    self.ledger.append_note(local_id, f"say: {text}")
                self.bus.publish("task.say", local_id=local_id, text=text)

        elif etype == "task.updated":
            await self._handle_task_updated(d)

        elif etype == "confirm.request":
            await self._handle_confirm_request(d)

        elif etype == "computer.safety.started":
            self.bus.publish(
                "safety.started",
                cmd_id=d.get("cmd_id"),
                target=d.get("target"),
                frame_seq=d.get("frame_seq"),
            )

        elif etype == "computer.safety.finished":
            self.ledger.audit(
                actor="freefall-gate",
                action="safety_verdict",
                target=str(d.get("cmd_id") or ""),
                risk=str(d.get("risk") or "unknown"),
                outcome=str(d.get("outcome") or ("withdrawn" if d.get("withdrawn") else "unknown")),
                detail=d,
            )
            self.bus.publish("safety.finished", **d)

        elif etype == "computer.commands":
            asyncio.create_task(self._handle_computer_commands(d))

        elif etype == "error":
            self.last_error = f"{d.get('code')}: {d.get('message')}"
            self.bus.publish("brain.error", code=d.get("code"), message=d.get("message"))

    async def _handle_task_updated(self, d: dict[str, Any]) -> None:
        ff_id = d.get("task_id")
        if ff_id is None:
            return
        ff_id = int(ff_id)
        b_state = str(d.get("state") or "active")
        b_notes = list(d.get("notes") or [])
        title = str(d.get("title") or "")

        rec = self.ledger.find_by_freefall_id(ff_id)
        if rec is None:
            # Check if we just dispatched a pilot task awaiting its freefall_id
            if self._last_dispatched_local_id is not None:
                cand = self.ledger.get_task(self._last_dispatched_local_id)
                if cand and cand.get("freefall_id") is None:
                    rec = self.ledger.update_task(cand["local_id"], freefall_id=ff_id)
        if rec is None:
            rec = self.ledger.create_task(title, mode=self.mode, source="external", freefall_id=ff_id, state=b_state)
            self.bus.publish(
                "task.external",
                local_id=rec["local_id"],
                freefall_id=ff_id,
                source="external",
                text=title,
                state=b_state,
            )

        outcome: str | None = rec.get("outcome")
        question: str | None = rec.get("question")
        if b_state in ("done", "stopped"):
            # Query control channel for authoritative MCP outcome ("needs_input" vs "completed")
            try:
                info = await self.control_call("task_status", id=ff_id)
                if isinstance(info, dict):
                    outcome = info.get("outcome") or ("stopped" if b_state == "stopped" else "completed")
                    if info.get("notes"):
                        b_notes = list(info["notes"])
            except Exception:
                outcome = "stopped" if b_state == "stopped" else "completed"

            outcome = normalize_freefall_outcome(
                rec.get("mode"),
                b_state,
                outcome,
                rec.get("outcome"),
            )
            if outcome == "needs_input":
                question = self.last_said or (b_notes[-1] if b_notes else "Freefall 需要你补充信息")
            self.power.release(f"task-{rec['local_id']}")
        elif b_state == "active":
            self.power.acquire(f"task-{rec['local_id']}")

        prev_state = rec["state"]
        prev_outcome = rec.get("outcome")
        # Late completion/running events MUST NEVER overwrite a task already stopped, failed, or stale_unknown
        if prev_state in PROTECTED_TERMINAL_STATES and b_state != prev_state:
            return
        updated = self.ledger.update_task(
            rec["local_id"],
            state=b_state,
            outcome=outcome,
            question=question,
            notes=b_notes,
        ) or rec

        # Publish SSE + Push notification on meaningful transitions
        if b_state == "active" and prev_state != "active":
            self.bus.publish(
                "task.running",
                local_id=updated["local_id"],
                freefall_id=ff_id,
                source=updated["source"],
                parent_local_id=updated.get("parent_local_id"),
                text=updated["text"],
                notes=updated["notes"],
                frame_seq=self._frame_seq,
            )
        elif b_state == "done" and (prev_state != "done" or prev_outcome != outcome):
            if outcome == "needs_input":
                self.bus.publish(
                    "task.needs_input",
                    local_id=updated["local_id"],
                    freefall_id=ff_id,
                    source=updated["source"],
                    parent_local_id=updated.get("parent_local_id"),
                    text=updated["text"],
                    question=question,
                    notes=updated["notes"],
                    frame_seq=self._frame_seq,
                )
                if updated["source"] == "pilot":
                    await self._emit_notify(
                        "Freefall · 需要你回答",
                        question or updated["text"],
                        {"local_id": updated["local_id"], "kind": "needs_input"},
                    )
            elif outcome == "previewed":
                self.bus.publish(
                    "task.previewed",
                    local_id=updated["local_id"],
                    freefall_id=ff_id,
                    agent="freefall",
                    state="done",
                    outcome="previewed",
                    source=updated["source"],
                    parent_local_id=updated.get("parent_local_id"),
                    text=updated["text"],
                    notes=updated["notes"],
                    frame_seq=self._frame_seq,
                )
                if updated["source"] == "pilot":
                    await self._emit_notify(
                        "Freefall · 已演练（未操作电脑）",
                        updated["text"][:120],
                        {"local_id": updated["local_id"], "kind": "previewed"},
                    )
            else:
                self.bus.publish(
                    "task.completed",
                    local_id=updated["local_id"],
                    freefall_id=ff_id,
                    agent="freefall",
                    state="done",
                    outcome=outcome or "completed",
                    source=updated["source"],
                    parent_local_id=updated.get("parent_local_id"),
                    text=updated["text"],
                    notes=updated["notes"],
                    frame_seq=self._frame_seq,
                )
                if updated["source"] == "pilot":
                    summary = (updated["notes"][-1] if updated["notes"] else updated["text"])[:140]
                    await self._emit_notify(
                        "Freefall · 已收到回复",
                        summary,
                        {"local_id": updated["local_id"], "kind": "completed"},
                    )
        elif b_state == "stopped" and prev_state != "stopped":
            self.bus.publish(
                "task.stopped",
                local_id=updated["local_id"],
                freefall_id=ff_id,
                source=updated["source"],
                parent_local_id=updated.get("parent_local_id"),
                text=updated["text"],
                notes=updated["notes"],
                frame_seq=self._frame_seq,
            )
            if updated["source"] == "pilot":
                await self._emit_notify(
                    "Freefall · 已停止",
                    updated["text"][:120],
                    {"local_id": updated["local_id"], "kind": "stopped"},
                )

    async def _handle_confirm_request(self, d: dict[str, Any]) -> None:
        confirm_id = str(d.get("confirm_id") or "")
        if not confirm_id:
            return
        cmd_id = str(d.get("cmd_id") or "")
        summary = str(d.get("summary") or "Freefall 请求执行敏感操作")
        countdown_s = int(d.get("countdown_s") or 60)
        # C1: Match confirm ONLY to Freefall tasks (never grab another agent's task!)
        ff_task_id = d.get("task_id")
        local_task_id: int | None = None
        if ff_task_id is not None:
            matched = self.ledger.find_by_freefall_id(int(ff_task_id))
            if matched and matched.get("agent") == "freefall":
                local_task_id = matched["local_id"]
        if local_task_id is None:
            active_ff = self.ledger.list_active_pilot_tasks(agent="freefall")
            if len(active_ff) == 1:
                local_task_id = active_ff[0]["local_id"]
            elif not active_ff and self._last_dispatched_local_id is not None:
                cand = self.ledger.get_task(self._last_dispatched_local_id)
                if cand and cand.get("agent") == "freefall" and cand.get("state") in ("queued", "active"):
                    local_task_id = cand["local_id"]

        self._pending_confirm_ids.add(confirm_id)
        rec = self.ledger.create_confirm(
            confirm_id,
            kind="freefall",
            summary=summary,
            countdown_s=countdown_s,
            local_task_id=local_task_id,
            cmd_id=cmd_id,
            detail={
                "frame_seq": self._frame_seq,
                "mode": self.mode,
                "agent": "freefall",
                "task_unverified": local_task_id is None,
            },
            generation=self.stop_gate.generation,
        )
        self.bus.publish(
            "confirm.required",
            confirm_id=confirm_id,
            kind="freefall",
            local_id=local_task_id,
            cmd_id=cmd_id,
            summary=summary,
            countdown_s=countdown_s,
            expires_at=rec["expires_at"],
            frame_seq=self._frame_seq,
        )
        await self._emit_notify(
            "Freefall · 需要你审批操作",
            f"{summary}（{countdown_s}s 超时自动拒绝）",
            {"confirm_id": confirm_id, "local_id": local_task_id, "kind": "confirm", "priority": "high"},
        )

    async def reply_freefall_confirm(
        self,
        confirm_id: str,
        approved: bool,
        *,
        actor: str,
        source_ip: str | None = None,
        expected_generation: int | None = None,
    ) -> dict[str, Any]:
        rec = self.ledger.get_confirm(confirm_id)
        if rec is None or rec["kind"] != "freefall":
            raise KeyError("confirm not found")

        status = "approved" if approved else "rejected"
        # Atomic single-winner claim + generation & expiry verification BEFORE sending confirm.reply!
        resolved = self.ledger.resolve_confirm(
            confirm_id,
            status,
            actor,
            require_unexpired=approved,
            expected_generation=expected_generation if approved else None,
        )
        if resolved is None:
            raise ValueError("确认项已被处理、已失效或已过期")

        self._pending_confirm_ids.discard(confirm_id)
        if self.connected and self._ws is not None:
            await self._ws_send_json("confirm.reply", confirm_id=confirm_id, approved=bool(approved))
        self.ledger.audit(
            actor=actor,
            action="freefall_confirm",
            target=rec["summary"],
            risk="high",
            outcome=status,
            source_ip=source_ip,
            detail={"confirm_id": confirm_id, "cmd_id": rec.get("cmd_id")},
        )
        self.bus.publish("confirm.resolved", confirm_id=confirm_id, kind="freefall", status=status)
        return resolved

    async def _handle_computer_commands(self, d: dict[str, Any]) -> None:
        cmds = d.get("cmds") or []
        results: list[dict[str, Any]] = []
        try:
            gen = self.stop_gate.snapshot()
        except ControlLockedError:
            gen = None

        for item in cmds:
            if gen is None or not self.stop_gate.is_valid(gen):
                results.append({
                    "cmd_id": str(item.get("cmd_id") or ""),
                    "ok": False,
                    "error": "stopped by emergency stop",
                    "at": time.monotonic(),
                })
                continue
            seq = item.get("frame_seq") or item.get("seq")
            with self._viewport_lock:
                frame = self._frames_by_seq.get(int(seq)) if seq is not None else self._latest_frame
                if frame is None:
                    frame = self._latest_frame
            item_mode = str(item.get("mode") or self.mode)
            is_live = (item_mode == "drive") and self.drive_consent and (self.mode == "drive")
            res = await self.executor.execute_wire_item(item, frame, live=is_live, generation=gen)
            results.append(res)
            self.bus.publish(
                "command.executed",
                cmd_id=item.get("cmd_id"),
                line=item.get("line"),
                live=is_live,
                ok=res.get("ok"),
                error=res.get("error"),
            )
            # Push a fresh frame shortly after live mutation so the brain observes the effect
            if is_live and res.get("ok") and self.stop_gate.is_valid(gen):
                await asyncio.sleep(0.08)
                if self.stop_gate.is_valid(gen):
                    await self.push_single_frame()

        if self.connected and self._ws is not None and results:
            try:
                await self._ws_send_json("computer.command.results", results=results)
            except Exception as exc:
                logger.warning("Failed to send computer.command.results: %s", exc)

    # -- Public Operations --------------------------------------------------

    async def set_mode(self, mode: str, *, actor: str, source_ip: str | None = None) -> dict[str, Any]:
        gen = self.stop_gate.snapshot()
        if mode not in ("dry-run", "guide", "drive"):
            raise ValueError("mode must be dry-run, guide, or drive")
        if mode == "drive" and not self.cfg.allow_drive_mode:
            raise PermissionError("drive mode is disabled in config")
        if not self.connected:
            raise RuntimeError("Freefall brain is not connected")

        want_consent = mode == "drive"
        try:
            await self._ws_send_json("client.state", held=[], drive_consent=want_consent)
            await asyncio.wait_for(self.control_call("set_mode", mode=mode), timeout=10.0)
        except Exception:
            # Fail-closed rollback if mode switch fails or times out
            self.drive_consent = False
            self.mode = "dry-run"
            if self.connected and self._ws is not None:
                try:
                    await self._ws_send_json("client.state", held=[], drive_consent=False)
                except Exception:
                    pass
            raise

        if not self.stop_gate.is_valid(gen):
            # Emergency stop raced with mode switch — drop back to safe dry-run immediately
            self.drive_consent = False
            self.mode = "dry-run"
            if self.connected and self._ws is not None:
                try:
                    await self._ws_send_json("client.state", held=[], drive_consent=False)
                except Exception:
                    pass
            raise ControlLockedError("切换模式期间触发了急停，已自动回退到安全模式")

        self.drive_consent = want_consent
        self.mode = mode
        self.ledger.audit(
            actor=actor,
            action="set_mode",
            target=mode,
            risk="high" if mode == "drive" else "low",
            outcome="ok",
            source_ip=source_ip,
        )
        self.bus.publish("brain.mode", mode=self.mode, drive_consent=self.drive_consent)
        return {"mode": self.mode, "drive_consent": self.drive_consent}

    async def resume(self, *, actor: str = "mobile", source_ip: str | None = None) -> dict[str, Any]:
        """Explicitly unlock StopGate while keeping low permissions (dry-run)."""
        self.drive_consent = False
        self.mode = "dry-run"
        gen = self.stop_gate.resume()
        if self.connected and self._ws is not None:
            try:
                await self._ws_send_json("client.state", held=[], drive_consent=False)
            except Exception:
                pass
        return {"ok": True, "estop_locked": False, "generation": gen, "mode": self.mode}

    async def submit_task(
        self,
        text: str,
        *,
        mode: str | None = None,
        provider: str | None = None,
        parent_local_id: int | None = None,
        actor: str = "mobile",
        source_ip: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        gen = self.stop_gate.snapshot()
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Task text cannot be empty")
        if not self.connected:
            raise RuntimeError("Freefall brain is offline — check Freefall status")

        use_mode = mode or self.mode
        if use_mode == "drive" and not self.drive_consent:
            raise PermissionError("Drive mode requires explicit confirmation first")
        if use_mode not in ("dry-run", "guide", "drive"):
            raise ValueError(f"Unsupported mode: {use_mode}")

        self.last_said = ""
        await self.push_single_frame()
        if not self.stop_gate.is_valid(gen):
            raise ControlLockedError("派发前触发了急停，已取消任务")

        rec = self.ledger.create_task(
            cleaned,
            mode=use_mode,
            provider=provider or self.provider,
            source="pilot",
            parent_local_id=parent_local_id,
            state="queued",
            actor=actor,
            request_id=request_id,
        )
        self._last_dispatched_local_id = rec["local_id"]
        self.power.acquire(f"task-{rec['local_id']}")

        try:
            call_args: dict[str, Any] = {"text": cleaned, "mode": use_mode}
            if provider:
                call_args["provider"] = provider
            if not self.stop_gate.is_valid(gen):
                raise ControlLockedError("派发前触发了急停，已取消任务")
            info = await self.control_call("run_task", **call_args)
            ff_id = int(info["task_id"]) if isinstance(info, dict) and info.get("task_id") is not None else None
            if not self.stop_gate.is_valid(gen):
                # E-Stop arrived while run_task was in flight: mark stale_unknown and try to stop
                rec = self.ledger.update_task(
                    rec["local_id"],
                    freefall_id=ff_id,
                    state="stale_unknown",
                    outcome=None,
                    stale_reason="任务派发期间触发了急停，外部执行状态需核查",
                ) or rec
                self.power.release(f"task-{rec['local_id']}")
                return rec
            rec = self.ledger.update_task(
                rec["local_id"],
                freefall_id=ff_id,
                state=str(info.get("state") or "active") if isinstance(info, dict) else "active",
            ) or rec
        except ControlLockedError:
            self.power.release(f"task-{rec['local_id']}")
            self.ledger.update_task(rec["local_id"], state="stopped", outcome="stopped", reply="派发前已被急停拦截")
            raise
        except Exception as exc:
            self.power.release(f"task-{rec['local_id']}")
            self.ledger.update_task(rec["local_id"], state="failed", outcome="error", notes=[str(exc)])
            self.ledger.audit(
                actor=actor,
                action="task_submit",
                target=cleaned,
                outcome=f"error: {exc}",
                source_ip=source_ip,
            )
            raise

        self.ledger.audit(
            actor=actor,
            action="task_submit",
            target=cleaned,
            risk="medium" if use_mode == "drive" else "low",
            outcome="ok",
            source_ip=source_ip,
            detail={"local_id": rec["local_id"], "freefall_id": rec.get("freefall_id"), "mode": use_mode},
        )
        self.bus.publish(
            "task.created",
            local_id=rec["local_id"],
            freefall_id=rec.get("freefall_id"),
            source="pilot",
            parent_local_id=parent_local_id,
            text=cleaned,
            mode=use_mode,
            frame_seq=self._frame_seq,
        )
        return rec

    async def answer_task(
        self,
        local_id: int,
        answer: str,
        *,
        actor: str = "mobile",
        source_ip: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        orig = self.ledger.get_task(local_id)
        if orig is None:
            raise KeyError("task not found")
        if orig.get("outcome") != "needs_input":
            raise ValueError(f"Task #{local_id} does not need input (outcome={orig.get('outcome')})")
        cleaned_ans = answer.strip()
        if not cleaned_ans:
            raise ValueError("Answer cannot be empty")

        if request_id:
            existing = self.ledger.find_by_request_id(actor, request_id)
            if existing is not None:
                return existing

        notes_text = "\n".join(orig.get("notes") or [])
        followup = (
            f"继续之前的任务：{orig['text']}\n"
            f"你刚才的问题：{orig.get('question') or ''}\n"
            f"我的回答：{cleaned_ans}"
        )
        if notes_text:
            followup += f"\n此前记录：{notes_text[:400]}"

        # C2: Submit child task FIRST; ONLY record `answer` on parent after child is accepted!
        new_rec = await self.submit_task(
            followup,
            mode=orig["mode"] if orig["mode"] == self.mode else self.mode,
            parent_local_id=local_id,
            actor=actor,
            source_ip=source_ip,
            request_id=request_id,
        )
        self.ledger.update_task(local_id, answer=cleaned_ans)
        self.ledger.audit(
            actor=actor,
            action="task_answer",
            target=f"task #{local_id} -> #{new_rec['local_id']}",
            outcome="ok",
            source_ip=source_ip,
            detail={"answer": cleaned_ans[:200]},
        )
        return new_rec

    async def emergency_stop(
        self,
        *,
        actor: str = "mobile",
        source_ip: str | None = None,
        publish_event: bool = True,
        already_tripped: bool = False,
    ) -> dict[str, Any]:
        """Multi-layer emergency stop with honest separation between local blocking and external confirmation."""
        t0 = time.monotonic()
        if not already_tripped:
            self.stop_gate.trip()
        released = self.executor.release_all()
        local_block_ms = int((time.monotonic() - t0) * 1000)
        via = "local_killswitch"

        # Cancel pending freefall confirms safely with approved=False
        for cid in list(self._pending_confirm_ids):
            self._pending_confirm_ids.discard(cid)
            self.ledger.resolve_confirm(cid, "cancelled", f"estop:{actor}")
            if self.connected and self._ws is not None:
                try:
                    await self._ws_send_json("confirm.reply", confirm_id=cid, approved=False)
                except Exception:
                    pass
            self.bus.publish("confirm.resolved", confirm_id=cid, kind="freefall", status="cancelled")

        active_freefall = self.ledger.list_active_pilot_tasks(agent="freefall")
        existing_stale_ff = self.ledger.list_stale_pilot_tasks(agent="freefall")
        managed_alive = bool(self.spawn_brain and self._proc is not None and self._proc.poll() is None)
        need_external_confirm = bool(active_freefall) or bool(existing_stale_ff) or self.connected or managed_alive

        t_ext0 = time.monotonic()
        stop_confirmed = False
        if self.connected and self._ws is not None:
            try:
                await self._ws_send_json("computer.input.nack", scope="escape", reason="pilot_estop")
                via = "ws_nack"
            except Exception:
                pass
            try:
                await asyncio.wait_for(self.control_call("stop"), timeout=1.5)
                via = "mcp_stop" if via == "local_killswitch" else "ws_nack+control"
                stop_confirmed = True
            except Exception:
                pass

        # Verify no active task remains in brain within 2s; otherwise kill managed process tree
        if stop_confirmed and self.connected:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                try:
                    tasks = await asyncio.wait_for(self.control_call("tasks"), timeout=0.6)
                    still_active = [t for t in (tasks or []) if t.get("state") == "active"]
                    if not still_active:
                        break
                except Exception:
                    stop_confirmed = False
                    break
                await asyncio.sleep(0.15)
            else:
                stop_confirmed = False

        if not stop_confirmed and self.spawn_brain and self._proc is not None and self._proc.poll() is None:
            killed = self._terminate_brain_process()
            await self._close_ws()
            if killed:
                stop_confirmed = True
                via = "kill_tree"

        confirm_ms = int((time.monotonic() - t_ext0) * 1000)

        # Unresolved stale_unknown tasks keep repeated E-Stop honestly `partial` until reconciled/confirmed!
        unresolved_stale = [st for st in existing_stale_ff if not stop_confirmed]
        brain_confirmed = ((not need_external_confirm) or stop_confirmed) and (not unresolved_stale)
        task_receipts: list[dict[str, Any]] = []
        for st in unresolved_stale:
            task_receipts.append({
                "local_id": st["local_id"],
                "agent": "freefall",
                "status": "stale_unknown",
                "detail": st.get("stale_reason") or "先前急停未能确认外部状态，仍需核查电脑",
            })
        for active in active_freefall:
            self.power.release(f"task-{active['local_id']}")
            if brain_confirmed:
                self.ledger.update_task(active["local_id"], state="stopped", outcome="stopped")
                task_receipts.append({
                    "local_id": active["local_id"],
                    "agent": "freefall",
                    "status": "stopped",
                    "detail": "Freefall 已确认停止",
                })
            else:
                self.ledger.update_task(
                    active["local_id"],
                    state="stale_unknown",
                    outcome=None,
                    stale_reason="本机已拦截输入，但未能确认 Freefall 外部状态，请查看电脑核实",
                )
                task_receipts.append({
                    "local_id": active["local_id"],
                    "agent": "freefall",
                    "status": "stale_unknown",
                    "detail": "未能确认 Freefall 外部执行已停止",
                })

        # Drop drive consent back to dry-run on emergency stop for safety
        if self.drive_consent or self.mode == "drive":
            self.drive_consent = False
            self.mode = "dry-run"
            if self.connected and self._ws is not None:
                try:
                    await self._ws_send_json("client.state", held=[], drive_consent=False)
                except Exception:
                    pass

        stop_status = "confirmed" if brain_confirmed else "partial"
        if not brain_confirmed and via == "local_killswitch":
            via = "local_only_unconfirmed"
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        result = {
            "ok": stop_status == "confirmed",
            "local_blocked": True,
            "stop_status": stop_status,
            "brain_stop_confirmed": brain_confirmed,
            "estop_locked": self.stop_gate.is_stopped,
            "via": via,
            "local_block_ms": local_block_ms,
            "confirm_ms": confirm_ms,
            "elapsed_ms": elapsed_ms,
            "released": released,
            "mode": self.mode,
            "tasks": task_receipts,
        }
        if publish_event:
            self.ledger.audit(
                actor=actor,
                action="emergency_stop",
                target="freefall",
                risk="high",
                outcome=f"{stop_status}:{via}",
                source_ip=source_ip,
                detail=result,
            )
            self.bus.publish("stop.result", **result)
        return result

    async def _emit_notify(self, title: str, message: str, meta: dict[str, Any]) -> None:
        if self.notify_callback:
            try:
                await self.notify_callback(title, message, meta)
            except Exception as exc:
                logger.debug("Notify callback failed: %s", exc)
