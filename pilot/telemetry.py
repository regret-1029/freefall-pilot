"""Privacy-safe monotonic-clock latency telemetry & diagnostics store.

Records ONLY numeric timings (milliseconds), byte sizes, quality tiers, and coarse
error/stall categories in bounded ring buffers. NEVER stores audio, screenshots,
task prompts, transcripts, file paths, or credentials.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 1)
    idx = min(len(sorted_vals) - 1, max(0, int(round((len(sorted_vals) - 1) * pct))))
    return round(sorted_vals[idx], 1)


@dataclass
class _MetricBucket:
    samples: deque[float] = field(default_factory=lambda: deque(maxlen=256))
    total_attempts: int = 0
    errors: int = 0
    timeouts: int = 0

    def record(self, value_ms: float | None = None, *, error: bool = False, timeout: bool = False) -> None:
        self.total_attempts += 1
        if error:
            self.errors += 1
        if timeout:
            self.timeouts += 1
        if value_ms is not None and value_ms >= 0:
            self.samples.append(float(value_ms))

    def summary(self) -> dict[str, Any]:
        vals = sorted(self.samples)
        return {
            "count": len(vals),
            "attempts": self.total_attempts,
            "errors": self.errors,
            "timeouts": self.timeouts,
            "p50_ms": _percentile(vals, 0.50),
            "p95_ms": _percentile(vals, 0.95),
            "max_ms": round(vals[-1], 1) if vals else None,
        }


class PilotTelemetry:
    """Thread-safe ring-buffer latency & reliability diagnostics collector."""

    ALLOWED_CLIENT_METRICS: frozenset[str] = frozenset({
        "tap_feedback_ms",
        "screen_decode_ms",
        "screen_rtt_ms",
        "screen_interframe_ms",
        "switch_confirm_ms",
        "voice_stop_ms",
        "voice_text_ms",
        "voice_first_result_ms",
    })

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started_mono = time.monotonic()
        self._metrics: dict[str, _MetricBucket] = {}
        self._frame_bytes: deque[int] = deque(maxlen=256)
        self._counters: dict[str, int] = {
            "stream_stalls": 0,
            "stream_reconnects": 0,
            "stale_quality_dropped": 0,
            "voice_draft_fallbacks": 0,
            "agent_switch_rejected": 0,
            "model_unsupported_blocked": 0,
        }
        self._error_categories: dict[str, int] = {}
        self._active_quality: str = "auto"

    def _bucket(self, name: str) -> _MetricBucket:
        b = self._metrics.get(name)
        if b is None:
            b = _MetricBucket()
            self._metrics[name] = b
        return b

    def record_ms(self, name: str, value_ms: float | None = None, *, error: bool = False, timeout: bool = False) -> None:
        with self._lock:
            self._bucket(name).record(value_ms, error=error, timeout=timeout)

    def record_frame(
        self,
        *,
        capture_ms: float,
        encode_ms: float,
        frame_bytes: int,
        quality: str,
    ) -> None:
        with self._lock:
            self._bucket("capture_ms").record(capture_ms)
            self._bucket("encode_ms").record(encode_ms)
            self._frame_bytes.append(max(0, int(frame_bytes)))
            self._active_quality = quality

    def inc(self, counter: str, delta: int = 1) -> None:
        with self._lock:
            self._counters[counter] = self._counters.get(counter, 0) + int(delta)

    def record_error_category(self, category: str) -> None:
        clean = "".join(ch for ch in (category or "unknown")[:48] if ch.isalnum() or ch in ("_", "-", ".")) or "unknown"
        with self._lock:
            self._error_categories[clean] = self._error_categories.get(clean, 0) + 1

    def ingest_client_metrics(self, payload: dict[str, Any]) -> None:
        """Accept sanitized numeric client metrics (rejects/ignores any arbitrary text fields)."""
        metrics = payload.get("metrics")
        if isinstance(metrics, dict):
            for k, v in metrics.items():
                if k not in self.ALLOWED_CLIENT_METRICS:
                    continue
                if isinstance(v, (int, float)) and 0 <= float(v) <= 600_000:
                    self.record_ms(k, float(v))
                elif isinstance(v, dict):
                    ms = v.get("ms")
                    self.record_ms(
                        k,
                        float(ms) if isinstance(ms, (int, float)) and 0 <= float(ms) <= 600_000 else None,
                        error=bool(v.get("error")),
                        timeout=bool(v.get("timeout")),
                    )
        counters = payload.get("counters")
        if isinstance(counters, dict):
            for ck in ("stream_stalls", "stream_reconnects", "stale_quality_dropped", "voice_draft_fallbacks"):
                val = counters.get(ck)
                if isinstance(val, int) and 0 < val <= 1000:
                    self.inc(ck, val)
        err_cat = payload.get("error_category")
        if isinstance(err_cat, str) and err_cat.strip():
            self.record_error_category(err_cat.strip())

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            fb = sorted(self._frame_bytes)
            frame_kb = {
                "count": len(fb),
                "p50_kb": round(fb[len(fb) // 2] / 1024.0, 1) if fb else None,
                "p95_kb": round(fb[min(len(fb) - 1, int(round((len(fb) - 1) * 0.95)))] / 1024.0, 1) if fb else None,
                "avg_kb": round((sum(fb) / len(fb)) / 1024.0, 1) if fb else None,
            }
            return {
                "uptime_s": int(round(time.monotonic() - self._started_mono)),
                "active_quality": self._active_quality,
                "privacy_notice": "仅记录单调时钟耗时、帧体积与粗粒度错误分类，不保存语音、画面、任务正文或凭据",
                "metrics": {k: b.summary() for k, b in sorted(self._metrics.items())},
                "frame_size": frame_kb,
                "counters": dict(self._counters),
                "error_categories": dict(self._error_categories),
            }
