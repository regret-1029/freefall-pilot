"""Viewport targeting, frame-version barrier, per-session quality isolation, and adaptive capture loop."""

from __future__ import annotations

import asyncio
import inspect
import io
import logging
import sys
import time
from dataclasses import replace
from typing import Any

from PIL import Image

from ..win_input import (
    CapturedFrame,
    capture_raw_screen,
    capture_scaled_screen_jpeg,
    capture_screen_jpeg,
    encode_frame_jpeg,
    focus_window_by_hwnd as _default_focus_hwnd,
    reencode_jpeg_bytes,
)

logger = logging.getLogger("pilot.brain")

TIER_PRESETS: dict[str, tuple[int, int, int]] = {
    "turbo": (960, 54, 2),
    "smooth": (1280, 64, 2),
    "hd": (1920, 84, 0),
    "native": (3840, 94, 0),
}
TIER_CODES: dict[str, int] = {
    "turbo": 1,
    "smooth": 2,
    "hd": 3,
    "native": 4,
}


def normalize_quality(quality: str | None) -> str:
    q = (quality or "").strip().lower()
    if q == "ultra":
        return "native"
    if q in ("auto", "turbo", "smooth", "hd", "native"):
        return q
    return "auto"


class ViewportCaptureMixin:
    """Provides thread-safe viewport scoping, versioned frame barriers, and per-session quality streaming."""

    def set_stream_quality(self, quality: str) -> str:
        q = normalize_quality(quality)
        with self._viewport_lock:
            self.stream_quality = q
        self.request_immediate_frame()
        return q

    def register_stream_viewer(
        self,
        viewer_id: str,
        quality: str | None = None,
        *,
        is_remote: bool = False,
        quality_gen: int = 1,
    ) -> dict[str, Any]:
        q = normalize_quality(quality or getattr(self, "stream_quality", "auto"))
        eff = self.resolve_effective_tier(q, is_remote=is_remote)
        info = {
            "viewer_id": viewer_id,
            "quality": q,
            "effective_tier": eff,
            "quality_gen": int(quality_gen),
            "is_remote": bool(is_remote),
            "created_at": time.monotonic(),
        }
        with self._viewport_lock:
            self._stream_viewers[viewer_id] = info
            self.active_mjpeg_viewers = max(self.active_mjpeg_viewers + 1, len(self._stream_viewers))
        self.request_immediate_frame()
        return dict(info)

    def update_stream_viewer(
        self,
        viewer_id: str,
        *,
        quality: str | None = None,
        effective_tier: str | None = None,
        quality_gen: int | None = None,
    ) -> dict[str, Any] | None:
        with self._viewport_lock:
            cur = self._stream_viewers.get(viewer_id)
            if cur is None:
                return None
            if quality is not None:
                q = normalize_quality(quality)
                cur["quality"] = q
                if effective_tier is None:
                    cur["effective_tier"] = self.resolve_effective_tier(q, is_remote=bool(cur.get("is_remote")))
            if effective_tier is not None and effective_tier in TIER_PRESETS:
                cur["effective_tier"] = effective_tier
            if quality_gen is not None:
                cur["quality_gen"] = int(quality_gen)
            snap = dict(cur)
        self.request_immediate_frame()
        return snap

    def unregister_stream_viewer(self, viewer_id: str) -> None:
        with self._viewport_lock:
            existed = self._stream_viewers.pop(viewer_id, None) is not None
            if existed:
                self.active_mjpeg_viewers = max(len(self._stream_viewers), self.active_mjpeg_viewers - 1)

    def viewer_info(self, viewer_id: str) -> dict[str, Any] | None:
        with self._viewport_lock:
            cur = self._stream_viewers.get(viewer_id)
            return dict(cur) if cur is not None else None

    @staticmethod
    def resolve_effective_tier(quality: str, *, is_remote: bool = False, settle_crisp: bool = False) -> str:
        q = normalize_quality(quality)
        if q != "auto":
            return q
        if settle_crisp:
            return "hd"
        return "turbo" if is_remote else "smooth"

    def _primary_capture_tier(self) -> str:
        with self._viewport_lock:
            if self._stream_viewers:
                tiers = [str(v.get("effective_tier") or "smooth") for v in self._stream_viewers.values()]
                # Prefer the first active viewer's tier as primary so single-viewer sessions do zero extra encodes
                return tiers[0] if tiers[0] in TIER_PRESETS else "smooth"
            return self.resolve_effective_tier(getattr(self, "stream_quality", "auto"), is_remote=False)

    def _default_capture(self, seq: int, *, target_hwnd: int | None = None) -> CapturedFrame | None:
        streaming = self.active_mjpeg_viewers > 0
        if streaming:
            tier = self._primary_capture_tier()
            max_edge, jq, sub = TIER_PRESETS.get(tier, TIER_PRESETS["smooth"])
            return capture_screen_jpeg(
                seq,
                max_edge=max_edge,
                jpeg_quality=jq,
                subsampling=sub,
                target_hwnd=target_hwnd,
                draw_cursor=True,
                fast_scale=True,
                quality_tier=tier,
            )
        return capture_screen_jpeg(
            seq,
            max_edge=max(self.cfg.capture_max_edge, 1920),
            jpeg_quality=max(self.cfg.jpeg_quality, 86),
            subsampling=0,
            target_hwnd=target_hwnd,
            draw_cursor=True,
            fast_scale=False,
            quality_tier="hd",
        )

    def get_frame_for_tier(self, frame: CapturedFrame, tier: str) -> CapturedFrame:
        """Return `frame` encoded at `tier`, sharing cached per-(seq, tier) encodings across viewers."""
        target_tier = tier if tier in TIER_PRESETS else "smooth"
        key = (frame.seq, target_tier)
        with self._viewport_lock:
            cached = self._encoded_cache.get(key)
            if cached is not None:
                return cached
            raw_entry = self._latest_raw

        if frame.quality_tier == target_tier:
            with self._viewport_lock:
                self._store_encoded_cache(key, frame)
            return frame

        max_edge, jq, sub = TIER_PRESETS[target_tier]
        if raw_entry is not None and raw_entry[0] == frame.seq and raw_entry[1] == self.viewport_version:
            encoded = encode_frame_jpeg(
                raw_entry[2],
                frame.seq,
                max_edge=max_edge,
                jpeg_quality=jq,
                subsampling=sub,
                draw_cursor=True,
                fast_scale=True,
                quality_tier=target_tier,
            )
        else:
            # Custom capture_fn or older frame: try Pillow re-encode, fall back cleanly on synthetic mock bytes
            try:
                jpeg_bytes, nw, nh, enc_ms = reencode_jpeg_bytes(
                    frame.jpeg,
                    max_edge=max_edge,
                    jpeg_quality=jq,
                    subsampling=sub,
                )
                encoded = replace(
                    frame,
                    jpeg=jpeg_bytes,
                    width=nw,
                    height=nh,
                    encode_ms=enc_ms,
                    quality_tier=target_tier,
                )
            except Exception:
                encoded = replace(frame, quality_tier=target_tier)

        with self._viewport_lock:
            self._store_encoded_cache(key, encoded)
        return encoded

    def _store_encoded_cache(self, key: tuple[int, str], frame: CapturedFrame) -> None:
        self._encoded_cache[key] = frame
        if len(self._encoded_cache) > 32:
            # Evict oldest frame sequences first
            min_seq = min(k[0] for k in self._encoded_cache)
            for k in [k for k in self._encoded_cache if k[0] == min_seq]:
                self._encoded_cache.pop(k, None)

    def _ensure_frame_events(self) -> tuple[asyncio.Event, asyncio.Event]:
        if self._frame_event is None:
            self._frame_event = asyncio.Event()
        if self._capture_wakeup is None:
            self._capture_wakeup = asyncio.Event()
        return self._frame_event, self._capture_wakeup

    def request_immediate_frame(self, *, from_input: bool = False) -> None:
        """Wake the capture loop immediately after user input so screen reaction stays <80ms."""
        if from_input:
            self._last_input_ts = time.monotonic()
        if self._capture_wakeup is not None:
            self._capture_wakeup.set()

    def seconds_since_last_input(self) -> float:
        ts = getattr(self, "_last_input_ts", 0.0)
        if ts <= 0:
            return 999.0
        return max(0.0, time.monotonic() - ts)

    async def wait_next_frame(self, last_seq: int, timeout: float = 0.5) -> CapturedFrame | None:
        """Wait with zero polling lag until a frame newer than `last_seq` is available."""
        frame = self._latest_frame
        if frame is not None and frame.seq != last_seq:
            return frame
        ev, _ = self._ensure_frame_events()
        ev.clear()
        frame = self._latest_frame
        if frame is not None and frame.seq != last_seq:
            return frame
        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        except TimeoutError:
            pass
        frame = self._latest_frame
        return frame if (frame is not None and frame.seq != last_seq) else None

    def _invoke_capture(self, seq: int, target_hwnd: int | None, *, prefer_raw: bool = False) -> tuple[CapturedFrame | None, Any]:
        """Return (primary_frame, optional_raw_capture).

        During active mobile streaming & trackpad interaction, uses the single-pass Win32 GDI
        StretchBlt fast path (~32ms total vs ~95ms full mss + PIL downscale) so cursor latency
        stays crisp and responsive. Falls back to full raw capture for multi-viewer or HD/native frames.
        """
        if getattr(self, "_uses_default_capture", False) and self._capture_fn == self._default_capture:
            streaming = self.active_mjpeg_viewers > 0
            recent_input = self.seconds_since_last_input() < 0.42
            with self._viewport_lock:
                viewer_count = len(self._stream_viewers)
            tier = self._primary_capture_tier() if streaming else "smooth"
            if streaming and recent_input and not prefer_raw and tier != "native":
                tier = "turbo"
            if prefer_raw and tier in ("turbo", "smooth"):
                tier = "hd"
            max_edge, jq, sub = TIER_PRESETS.get(tier, TIER_PRESETS["smooth"])

            if not prefer_raw and streaming and viewer_count <= 1 and tier in ("turbo", "smooth"):
                frame = capture_scaled_screen_jpeg(
                    seq,
                    max_edge=max_edge,
                    jpeg_quality=jq,
                    subsampling=sub,
                    target_hwnd=target_hwnd,
                    draw_cursor=True,
                    quality_tier=tier,
                )
                return frame, None

            raw = capture_raw_screen(target_hwnd=target_hwnd, draw_cursor=True)
            if raw is None:
                return None, None
            frame = encode_frame_jpeg(
                raw,
                seq,
                max_edge=max_edge,
                jpeg_quality=jq,
                subsampling=sub,
                draw_cursor=True,
                fast_scale=streaming,
                quality_tier=tier,
            )
            return frame, raw

        fn = self._capture_fn
        try:
            sig = inspect.signature(fn)
            if "target_hwnd" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                return fn(seq, target_hwnd=target_hwnd), None
        except (TypeError, ValueError):
            pass
        return fn(seq), None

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
                self._latest_raw = None
                self._encoded_cache.clear()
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
                with self._viewport_lock:
                    self.viewport_version += 1
                    self.viewport_hwnd = int(hwnd)
                    self.viewport_title = real_title[:48]
                    self.viewport_scope = "desktop_region"
                    self.viewport_status = "paused_unavailable"
                    self.viewport_error = "目标窗口已关闭或无法恢复，已暂停采集（未扩大到整屏）"
                    self._latest_frame = None
                    self._latest_raw = None
                    self._encoded_cache.clear()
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
            self._latest_raw = None
            self._encoded_cache.clear()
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

    async def push_single_frame(self, *, force_brain: bool = False, prefer_raw: bool = False) -> CapturedFrame | None:
        with self._viewport_lock:
            self._frame_seq += 1
            seq = self._frame_seq
            snap_version = self.viewport_version
            snap_hwnd = self.viewport_hwnd
        frame, raw = await asyncio.to_thread(self._invoke_capture, seq, snap_hwnd, prefer_raw=prefer_raw)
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
                    self._latest_raw = None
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
            if raw is not None:
                self._latest_raw = (seq, snap_version, raw)
            self._store_encoded_cache((seq, frame.quality_tier), frame)
            self._frames_by_seq[seq] = frame
            self._frame_order.append(seq)
            while len(self._frames_by_seq) > 12 and self._frame_order:
                old = self._frame_order.popleft()
                if old != seq:
                    self._frames_by_seq.pop(old, None)
        if self.telemetry is not None:
            self.telemetry.record_frame(
                capture_ms=frame.capture_ms,
                encode_ms=frame.encode_ms,
                frame_bytes=len(frame.jpeg),
                quality=frame.quality_tier,
            )
        if self._frame_event is not None:
            self._frame_event.set()
        if self.connected and self._ws is not None:
            now_mono = time.monotonic()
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
            # Clear BEFORE capture so any request_immediate_frame() fired DURING capture is NEVER lost!
            wakeup.clear()
            t0 = time.monotonic()
            try:
                await self.push_single_frame()
                self.power.tick_idle_check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Frame capture error: %s", exc)
            elapsed = time.monotonic() - t0
            if self.active_mjpeg_viewers > 0:
                if self.seconds_since_last_input() < 0.42:
                    # Active trackpad / WASD motion: run immediately with minimal inter-frame sleep (~30-40fps!)
                    delay_s = max(0.002, 0.025 - elapsed)
                else:
                    q_cur = self._primary_capture_tier()
                    target_period = 0.033 if q_cur == "turbo" else (0.042 if q_cur == "smooth" else (0.052 if q_cur == "hd" else 0.056))
                    delay_s = max(0.003, target_period - elapsed)
            elif self.watch_active:
                delay_s = max(0.05, 0.8 - elapsed)
            else:
                delay_s = max(0.1, max(base_interval, 1.0) - elapsed)
            if wakeup.is_set():
                continue
            try:
                await asyncio.wait_for(wakeup.wait(), timeout=delay_s)
            except TimeoutError:
                pass
