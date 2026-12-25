"""Independent lightweight Windows desktop status pill (Dynamic Island) with optional Lume layout follow.

Design & Privacy Invariants:
- 100% standalone: works on any Windows 10/11 PC with ZERO requirement to install Lume.
- Optional passive Lume layout follow: read-only window bounds check; NEVER modifies Lume files,
  NEVER injects into Lume processes, and NEVER binds to any specific drive letter.
- Strict privacy boundary: displays ONLY short status badges, tool name, model provenance badge,
  and task number — NEVER displays voice transcripts, prompts, file paths, secrets, or screenshots.
- Non-intrusive: uses WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST so it never steals focus,
  and applies WDA_EXCLUDEFROMCAPTURE so it never mirrors back into mobile screen streaming.
  If capture exclusion fails while streaming is active, automatically hides and falls back to tray.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Callable

logger = logging.getLogger("pilot.island")

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011


@dataclass(frozen=True)
class IslandRect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


def detect_lume_island_rect() -> IslandRect | None:
    """Passively detect a visible Lume Dynamic Island window near top of screen (read-only)."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        found: list[IslandRect] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            # Dynamic island pills live near top edge and are compact
            if rect.top > 180 or w < 80 or w > 900 or h < 20 or h > 260:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            title = ""
            if length > 0:
                buf = ctypes.create_unicode_buffer(min(length + 1, 128))
                user32.GetWindowTextW(hwnd, buf, len(buf))
                title = buf.value.lower()
            proc_name = ""
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value:
                hproc = kernel32.OpenProcess(0x1000, False, pid.value)
                if hproc:
                    try:
                        sz = wintypes.DWORD(260)
                        pbuf = ctypes.create_unicode_buffer(260)
                        if kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(sz)):
                            proc_name = pbuf.value.rsplit("\\", 1)[-1].lower()
                    finally:
                        kernel32.CloseHandle(hproc)
            is_lume = ("lume" in proc_name) or ("lume" in title and ("island" in title or "灵动岛" in title))
            if is_lume:
                found.append(IslandRect(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)))
                return False
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return found[0] if found else None
    except Exception:
        return None


def compute_island_position(
    *,
    screen_w: int,
    pill_w: int,
    lume_rect: IslandRect | None,
    follow_lume: bool,
) -> tuple[int, int, str]:
    """Compute (x, y, anchor_mode) for the floating pill without hardcoding any monitor layout."""
    if follow_lume and lume_rect is not None and lume_rect.width > 0:
        cx = lume_rect.left + lume_rect.width // 2
        x = max(12, min(max(12, screen_w - pill_w - 12), cx - pill_w // 2))
        y = max(10, lume_rect.bottom + 8)
        return x, y, "lume_follow"
    x = max(12, (screen_w - pill_w) // 2)
    return x, 14, "standalone_top"


def sanitize_short_label(value: str | None, max_len: int = 24) -> str:
    """Guarantee no paths, newlines, URLs, or prompt contents ever enter the desktop island UI."""
    s = (value or "").replace("\r", " ").replace("\n", " ").strip()
    if not s:
        return ""
    if "://" in s or ":\\" in s or ":/" in s or "sk-" in s.lower():
        return ""
    return s[:max_len]


class DesktopIslandController:
    """Authoritative privacy-safe state machine for the desktop status pill (shared by tray UI & API)."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        follow_lume: bool = True,
        hide_when_captured: bool = True,
        lume_detector: Callable[[], IslandRect | None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.enabled: bool = bool(enabled)
        self.follow_lume: bool = bool(follow_lume)
        self.hide_when_captured: bool = bool(hide_when_captured)
        self._lume_detector = lume_detector or detect_lume_island_rect

        self._phase: str = "idle"  # idle | listening | switching | running | confirm | estop | done | failed
        self._title: str = "掌舵待机"
        self._subtitle: str = ""
        self._tool_name: str = ""
        self._model_badge: str = ""
        self._task_id: int | None = None
        self._expires_at: float = 0.0
        self._capture_excluded: bool = False
        self._fallback_to_tray: bool = False
        self._anchor_mode: str = "standalone_top"
        self._lume_detected: bool = False
        self._overlay_thread: threading.Thread | None = None
        self._stop_overlay = threading.Event()
        self._streaming_active_fn: Callable[[], bool] | None = None

    def configure(
        self,
        *,
        enabled: bool | None = None,
        follow_lume: bool | None = None,
        hide_when_captured: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if enabled is not None:
                self.enabled = bool(enabled)
            if follow_lume is not None:
                self.follow_lume = bool(follow_lume)
            if hide_when_captured is not None:
                self.hide_when_captured = bool(hide_when_captured)
        return self.snapshot()

    def on_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Translate EventBus events into privacy-sanitized desktop pill states (zero prompt/path leakage!)."""
        now = time.monotonic()
        with self._lock:
            if event_type in ("stop.result", "estop.tripped", "estop.partial"):
                is_partial = event_type == "estop.partial" or str(payload.get("stop_status") or "") == "partial"
                self._phase = "estop"
                self._title = "急停锁定"
                self._subtitle = "已阻输入 · 外部任务待核查" if is_partial else "已阻止本机输入"
                self._expires_at = 0.0
            elif event_type in ("control.resumed", "estop.resumed"):
                self._phase = "idle"
                self._title = "掌舵已恢复"
                self._subtitle = ""
                self._expires_at = now + 2.5
            elif event_type == "confirm.required":
                self._phase = "confirm"
                self._title = "需要手机确认"
                self._subtitle = "高风险操作待批准"
                self._expires_at = 0.0
            elif event_type == "confirm.resolved":
                if self._phase == "confirm":
                    self._phase = "idle"
                    self._title = "确认已处理"
                    self._subtitle = ""
                    self._expires_at = now + 2.5
            elif event_type == "voice.state":
                vs = str(payload.get("state") or "")
                if vs == "listening":
                    self._phase = "listening"
                    self._title = "正在听写…"
                    self._subtitle = self._tool_name or "语音接收中"
                    self._expires_at = now + 20.0
                elif vs == "transcribing":
                    self._phase = "listening"
                    self._title = "正在识别语音…"
                    self._subtitle = self._tool_name
                    self._expires_at = now + 10.0
                else:
                    if self._phase == "listening":
                        self._phase = "idle"
                        self._expires_at = 0.0
            elif event_type == "session.agent_selected":
                sn = sanitize_short_label(str(payload.get("short_name") or payload.get("selected_agent") or ""))
                mb = sanitize_short_label(str(payload.get("model_label") or ""), 32)
                self._tool_name = sn
                self._model_badge = mb
                if self._phase not in ("estop", "confirm"):
                    self._phase = "switching"
                    self._title = f"已切换 → {sn}" if sn else "已切换助手"
                    self._subtitle = mb
                    self._expires_at = now + 3.0
            elif event_type in ("task.created", "task.running", "task.queued"):
                lid = payload.get("local_id")
                ag = sanitize_short_label(str(payload.get("agent") or self._tool_name or "AI"))
                self._task_id = int(lid) if isinstance(lid, int) else None
                self._tool_name = ag
                if self._phase not in ("estop", "confirm"):
                    self._phase = "running"
                    st_lbl = "排队中" if event_type == "task.queued" else "执行中"
                    self._title = f"{ag} · {st_lbl}" + (f" #{lid}" if lid else "")
                    self._subtitle = self._model_badge
                    self._expires_at = 0.0
            elif event_type == "task.model_reported":
                m = sanitize_short_label(str(payload.get("model") or ""), 28)
                if m:
                    self._model_badge = f"本次使用 {m}"
                    if self._phase == "running":
                        self._subtitle = self._model_badge
            elif event_type in ("task.completed", "task.relayed"):
                lid = payload.get("local_id")
                out = str(payload.get("outcome") or "")
                ag = sanitize_short_label(str(payload.get("agent") or self._tool_name or "AI"))
                if self._phase not in ("estop", "confirm"):
                    self._phase = "done"
                    if out in ("sent_unconfirmed", "copied", "launch_requested"):
                        self._title = f"{ag} · 已投递（待核实）"
                    else:
                        self._title = f"{ag} · 已完成" + (f" #{lid}" if lid else "")
                    self._subtitle = ""
                    self._expires_at = now + 4.0
            elif event_type in ("task.failed", "task.stopped"):
                lid = payload.get("local_id")
                ag = sanitize_short_label(str(payload.get("agent") or self._tool_name or "AI"))
                if self._phase != "estop":
                    self._phase = "failed" if event_type == "task.failed" else "done"
                    lbl = "执行失败" if event_type == "task.failed" else "已停止"
                    self._title = f"{ag} · {lbl}" + (f" #{lid}" if lid else "")
                    self._subtitle = ""
                    self._expires_at = now + 4.0

    def _current_view_unlocked(self) -> tuple[str, str, str, bool]:
        now = time.monotonic()
        if self._expires_at > 0 and now >= self._expires_at:
            self._phase = "idle"
            self._title = "掌舵待机"
            self._subtitle = ""
            self._expires_at = 0.0
        visible = self.enabled and (self._phase != "idle")
        if visible and self._fallback_to_tray:
            visible = False
        return self._phase, self._title, self._subtitle, visible

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            phase, title, subtitle, visible = self._current_view_unlocked()
            return {
                "enabled": self.enabled,
                "follow_lume": self.follow_lume,
                "hide_when_captured": self.hide_when_captured,
                "visible": visible,
                "phase": phase,
                "title": title,
                "subtitle": subtitle,
                "tool_name": self._tool_name,
                "model_badge": self._model_badge,
                "task_id": self._task_id,
                "lume_detected": self._lume_detected,
                "anchor_mode": self._anchor_mode,
                "capture_excluded": self._capture_excluded,
                "fallback_to_tray": self._fallback_to_tray,
            }

    def start_overlay(self, *, streaming_active_fn: Callable[[], bool] | None = None) -> None:
        """Start optional non-blocking Windows Tk overlay loop (used only by desktop tray entrypoint)."""
        if sys.platform != "win32":
            return
        self._streaming_active_fn = streaming_active_fn
        if self._overlay_thread is not None and self._overlay_thread.is_alive():
            return
        self._stop_overlay.clear()
        t = threading.Thread(target=self._run_overlay_loop, name="pilot-desktop-island", daemon=True)
        self._overlay_thread = t
        t.start()

    def stop_overlay(self) -> None:
        self._stop_overlay.set()
        t = self._overlay_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)

    def _run_overlay_loop(self) -> None:
        try:
            import tkinter as tk
        except Exception as exc:
            logger.info("Desktop island unavailable (tkinter missing): %s", exc)
            return

        try:
            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.configure(bg="#0F172A")
            root.withdraw()

            frame = tk.Frame(root, bg="#0F172A", padx=14, pady=7, highlightthickness=1, highlightbackground="#38BDF8")
            frame.pack(fill="both", expand=True)
            title_lbl = tk.Label(
                frame,
                text="掌舵待机",
                fg="#F8FAFC",
                bg="#0F172A",
                font=("Microsoft YaHei UI", 10, "bold"),
            )
            title_lbl.pack(anchor="center")
            sub_lbl = tk.Label(
                frame,
                text="",
                fg="#94A3B8",
                bg="#0F172A",
                font=("Microsoft YaHei UI", 8),
            )

            root.update_idletasks()
            raw_hwnd = int(root.winfo_id())
            user32 = ctypes.windll.user32
            user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetAncestor.restype = wintypes.HWND
            user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
            # Tkinter's winfo_id() may return a child HWND; resolve top-level GA_ROOT (2) for Win32 styles & capture affinity!
            hwnd = int(user32.GetAncestor(wintypes.HWND(raw_hwnd), 2) or raw_hwnd)
            # Apply WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST so overlay NEVER steals focus
            ex = user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
            user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST)
            # Exclude floating island from mss / Win32 screen capture to prevent phone mirror loops
            excl_ok = bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), WDA_EXCLUDEFROMCAPTURE))
            with self._lock:
                self._capture_excluded = excl_ok

            last_lume_check = 0.0
            lume_rect: IslandRect | None = None
            accent_by_phase = {
                "listening": "#38BDF8",
                "switching": "#60A5FA",
                "running": "#34D399",
                "confirm": "#F59E0B",
                "estop": "#EF4444",
                "failed": "#EF4444",
                "done": "#10B981",
                "idle": "#334155",
            }

            def _tick() -> None:
                nonlocal last_lume_check, lume_rect
                if self._stop_overlay.is_set():
                    root.quit()
                    return
                now = time.monotonic()
                if now - last_lume_check >= 2.0:
                    last_lume_check = now
                    lume_rect = self._lume_detector() if self.follow_lume else None
                    with self._lock:
                        self._lume_detected = lume_rect is not None

                streaming = bool(self._streaming_active_fn()) if self._streaming_active_fn else False
                with self._lock:
                    self._fallback_to_tray = bool(streaming and self.hide_when_captured and not self._capture_excluded)
                    phase, title, subtitle, visible = self._current_view_unlocked()
                    follow = self.follow_lume

                if not visible:
                    root.withdraw()
                else:
                    frame.configure(highlightbackground=accent_by_phase.get(phase, "#38BDF8"))
                    title_lbl.configure(text=title)
                    if subtitle:
                        sub_lbl.configure(text=subtitle)
                        if not sub_lbl.winfo_ismapped():
                            sub_lbl.pack(anchor="center")
                    else:
                        if sub_lbl.winfo_ismapped():
                            sub_lbl.pack_forget()
                    root.update_idletasks()
                    pw = max(168, root.winfo_reqwidth())
                    ph = max(34, root.winfo_reqheight())
                    sw = root.winfo_screenwidth()
                    x, y, mode = compute_island_position(
                        screen_w=sw,
                        pill_w=pw,
                        lume_rect=lume_rect,
                        follow_lume=follow,
                    )
                    with self._lock:
                        self._anchor_mode = mode
                    root.geometry(f"{pw}x{ph}+{x}+{y}")
                    root.deiconify()
                root.after(180, _tick)

            root.after(120, _tick)
            root.mainloop()
            try:
                root.destroy()
            except Exception:
                pass
            del title_lbl, sub_lbl, frame, root
            import gc as _gc

            _gc.collect()
        except Exception as exc:
            logger.debug("Desktop island loop exited cleanly: %s", exc)
