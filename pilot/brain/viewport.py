"""Viewport targeting, frame-version barrier, adaptive capture loop, and window-watch detector."""

from __future__ import annotations

import asyncio
import inspect
import io
import logging
import sys
import time
from typing import Any

from PIL import Image

from ..win_input import CapturedFrame, capture_screen_jpeg, focus_window_by_hwnd as _default_focus_hwnd

logger = logging.getLogger("pilot.brain")


class ViewportCaptureMixin:
    """Provides thread-safe viewport scoping, versioned frame barriers, and adaptive FPS capture."""

    def set_stream_quality(self, quality: str) -> str:
        q = (quality or "").strip().lower()
        if q == "ultra":
            q = "native"
        if q not in ("turbo", "smooth", "hd", "native"):
            q = "native"
        with self._viewport_lock:
            self.stream_quality = q
        self.request_immediate_frame()
        return q

    def _default_capture(self, seq: int, *, target_hwnd: int | None = None) -> CapturedFrame | None:
        streaming = self.active_mjpeg_viewers > 0
        q = getattr(self, "stream_quality", "native")
        if streaming:
            if q in ("native", "ultra"):
                # 1:1 pixel-exact zero-downscale native capture up to true 4K (3840px), 4:4:4 q=94
                max_edge, jq, sub = 3840, 94, 0
            elif q == "turbo":
                # Ultra-light 5G / relay preset: ~45-57 KB/frame so single-frame latency stays < 250ms over 2-3 Mbps!
                max_edge, jq, sub = 1024, 56, 2
            elif q == "smooth":
                max_edge, jq, sub = 1280, 68, 2
            else:
                # "hd": 1080p/1200p 4:4:4 for good Wi-Fi
                max_edge, jq, sub = 1920, 86, 0
            return capture_screen_jpeg(
                seq,
                max_edge=max_edge,
                jpeg_quality=jq,
                subsampling=sub,
                target_hwnd=target_hwnd,
                draw_cursor=True,
                fast_scale=True,
            )
        return capture_screen_jpeg(
            seq,
            max_edge=max(self.cfg.capture_max_edge, 3840),
            jpeg_quality=max(self.cfg.jpeg_quality, 94),
            subsampling=0,
            target_hwnd=target_hwnd,
            draw_cursor=True,
            fast_scale=False,
        )

    def _ensure_frame_events(self) -> tuple[asyncio.Event, asyncio.Event]:
        if self._frame_event is None:
            self._frame_event = asyncio.Event()
        if self._capture_wakeup is None:
            self._capture_wakeup = asyncio.Event()
        return self._frame_event, self._capture_wakeup

    def request_immediate_frame(self) -> None:
        """Wake the capture loop immediately after user input so screen reaction stays <80ms."""
        if self._capture_wakeup is not None:
            self._capture_wakeup.set()

    async def wait_next_frame(self, last_seq: int, timeout: float = 0.5) -> CapturedFrame | None:
        """Wait with zero polling lag until a frame newer than `last_seq` is available."""
        frame = self._latest_frame
        if frame is not None and frame.seq != last_seq:
            return frame
        ev, _ = self._ensure_frame_events()
        ev.clear()
        # Re-check after clear to eliminate lost-wakeup race
        frame = self._latest_frame
        if frame is not None and frame.seq != last_seq:
            return frame
        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        except TimeoutError:
            pass
        frame = self._latest_frame
        return frame if (frame is not None and frame.seq != last_seq) else None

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
            bc_mod = sys.modules.get("pilot.brain_client")
            focus_fn = getattr(bc_mod, "focus_window_by_hwnd", _default_focus_hwnd) if bc_mod else _default_focus_hwnd
            ok, focused_title = focus_fn(int(hwnd))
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

    @property
    def latest_frame(self) -> CapturedFrame | None:
        return self._latest_frame

    async def push_single_frame(self, *, force_brain: bool = False) -> CapturedFrame | None:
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
        if self._frame_event is not None:
            self._frame_event.set()
        if self.connected and self._ws is not None:
            now_mono = time.monotonic()
            # Throttle brain WebSocket uploads to <=2 FPS during high-FPS mobile streaming
            if force_brain or self.active_mjpeg_viewers <= 0 or (now_mono - self._last_brain_frame_ts) >= 0.5:
                self._last_brain_frame_ts = now_mono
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
        _, wakeup = self._ensure_frame_events()
        while self._running:
            t0 = time.monotonic()
            try:
                await self.push_single_frame()
                self.power.tick_idle_check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Frame capture error: %s", exc)
            elapsed = time.monotonic() - t0
            # Adaptive pacing: ~22 FPS Turbo (45ms), ~20 FPS Smooth (50ms), ~18 FPS HD (55ms), ~17 FPS Native (58ms)
            if self.active_mjpeg_viewers > 0:
                q_cur = getattr(self, "stream_quality", "native")
                target_period = 0.045 if q_cur == "turbo" else (0.050 if q_cur == "smooth" else (0.055 if q_cur == "hd" else 0.058))
                delay_s = max(0.004, target_period - elapsed)
            elif self.watch_active:
                delay_s = max(0.05, 0.8 - elapsed)
            else:
                delay_s = max(0.1, max(base_interval, 1.0) - elapsed)
            wakeup.clear()
            try:
                await asyncio.wait_for(wakeup.wait(), timeout=delay_s)
            except TimeoutError:
                pass
