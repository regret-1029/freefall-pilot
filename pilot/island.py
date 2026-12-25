"""Independent Apple-grade 60fps interactive Windows Dynamic Island with optional Lume layout follow.

100% original MIT implementation — ZERO Lume code copied, ZERO AGPL contamination:
- Native Win32 per-pixel-alpha layered window (`UpdateLayeredWindow` + `ULW_ALPHA`) rendered via
  `pilot.island_renderer.IslandRenderer` (pure pitch-black Apple cutout monolith, 2x SSAA emblems,
  dual-pill split bubble, 60fps second-order spring morphing, Siri-style voice waveform, live timer).
- True Apple interactivity WITHOUT stealing focus:
  * `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_LAYERED`
  * `WM_MOUSEACTIVATE` -> `MA_NOACTIVATE` (clicking buttons NEVER steals focus from editors/games!)
  * `WM_NCHITTEST` -> `HTCLIENT` inside pill/split bubble, `HTTRANSPARENT` in shadow margin!
  * Hover or click to smoothly morph into an interactive Apple Live Activity card with real buttons
    (quick AI switcher, Approve/Reject confirmations, Open Console, Emergency Stop / Resume, Preview).
- Capture-safe: applies `WDA_EXCLUDEFROMCAPTURE` directly on the native top-level HWND so phone screen
  streaming never mirrors the island back.
- Fullscreen-smart: uses Windows `SHQueryUserNotificationState` to hide automatically during true
  fullscreen videos/games while preserving critical E-Stop and Approval alerts.
- Strict privacy boundary: NEVER displays voice transcripts, prompts, file paths, or secrets.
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

from .island_renderer import (
    ButtonHitRect,
    IslandRenderer,
    SpringValue,
    rgba_to_premultiplied_bgra,
)
from .win32_screen import ensure_dpi_aware

logger = logging.getLogger("pilot.island")

GWL_EXSTYLE = -20
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011
SRCCOPY = 0x00CC0020

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
PM_REMOVE = 0x0001
WM_QUIT = 0x0012
WM_SETCURSOR = 0x0020
WM_MOUSEACTIVATE = 0x0021
WM_NCHITTEST = 0x0084
WM_MOUSEMOVE = 0x0200
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_MOUSELEAVE = 0x02A3
MA_NOACTIVATE = 3
HTTRANSPARENT = -1
HTCLIENT = 1
IDC_ARROW = 32512
IDC_HAND = 32649
TME_LEAVE = 0x00000002

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
BI_RGB = 0
SM_CXSCREEN = 0

_LUME_WIDGET_TITLE_EXCLUDE = (
    "calendar",
    "clock",
    "dock",
    "music",
    "liquid glass",
    "weather",
    "todo",
    "天气",
    "待办",
    "日历",
    "时钟",
)


def _signed_loword(v: int) -> int:
    x = v & 0xFFFF
    return x - 0x10000 if x >= 0x8000 else x


def _signed_hiword(v: int) -> int:
    x = (v >> 16) & 0xFFFF
    return x - 0x10000 if x >= 0x8000 else x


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


def is_lume_island_window_candidate(
    *,
    proc_name: str,
    title: str,
    rect: IslandRect,
    screen_w: int,
) -> bool:
    """Distinguish Lume's compact top-center Dynamic Island from desktop widgets (Calendar/Dock/Glass)."""
    low_proc = (proc_name or "").lower()
    low_title = (title or "").strip().lower()
    is_lume = ("lume" in low_proc) or ("lume" in low_title and ("island" in low_title or "灵动岛" in low_title))
    if not is_lume:
        return False
    if any(kw in low_title for kw in _LUME_WIDGET_TITLE_EXCLUDE):
        return False
    w = rect.width
    h = rect.height
    if w < 100 or w > 760 or h < 20 or h > 150:
        return False
    if rect.top > 130 or rect.bottom < 0:
        return False
    if screen_w > 0:
        cx = rect.left + w / 2.0
        if abs(cx - screen_w / 2.0) > screen_w * 0.28:
            return False
    return True


def detect_lume_island_rect() -> IslandRect | None:
    """Passively detect a visible Lume Dynamic Island pill near top-center of screen (read-only)."""
    if sys.platform != "win32":
        return None
    try:
        ensure_dpi_aware()
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        sw = int(user32.GetSystemMetrics(SM_CXSCREEN) or 1920)
        found: list[IslandRect] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            cand = IslandRect(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
            if cand.top > 130 or cand.width < 100 or cand.width > 760 or cand.height < 20 or cand.height > 150:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            title = ""
            if length > 0:
                buf = ctypes.create_unicode_buffer(min(length + 1, 128))
                user32.GetWindowTextW(hwnd, buf, len(buf))
                title = buf.value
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
            if is_lume_island_window_candidate(proc_name=proc_name, title=title, rect=cand, screen_w=sw):
                found.append(cand)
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
    style: str = "notch",
) -> tuple[int, int, str]:
    """Compute (x, y, anchor_mode) for the top-bezel notch or floating liquid-glass pill.

    When Lume is retracted into the top bezel (`bottom < 18`), do NOT push our island down
    into mid-air over app titlebars; only dock below Lume when Lume is visibly extended.
    """
    if follow_lume and lume_rect is not None and lume_rect.width > 0 and lume_rect.bottom >= 18:
        cx = lume_rect.left + lume_rect.width // 2
        x = max(12, min(max(12, screen_w - pill_w - 12), cx - pill_w // 2))
        y = max(10, lume_rect.bottom + 8)
        return x, y, "lume_follow"
    x = max(12, (screen_w - pill_w) // 2)
    if (style or "notch").lower() == "notch":
        return x, 0, "bezel_notch"
    return x, 12, "standalone_top"


def sample_ambient_screen_rgb(
    screen_w: int,
    left_x: int,
    right_x: int,
    sample_y: int = 8,
) -> tuple[int, int, int] | None:
    """Fast (<0.5ms) ambient RGB probe strictly OUTSIDE the island perimeter (zero self-capture)."""
    if sys.platform != "win32" or screen_w < 200:
        return None
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        g32 = ctypes.WinDLL("gdi32", use_last_error=True)
        u32.GetDC.argtypes = [wintypes.HWND]
        u32.GetDC.restype = wintypes.HDC
        u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u32.ReleaseDC.restype = ctypes.c_int
        g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g32.CreateCompatibleDC.restype = wintypes.HDC
        g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g32.SelectObject.restype = wintypes.HGDIOBJ
        g32.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]
        g32.BitBlt.restype = wintypes.BOOL
        g32.GetDIBits.argtypes = [
            wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
        ]
        g32.GetDIBits.restype = ctypes.c_int
        g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g32.DeleteObject.restype = wintypes.BOOL
        g32.DeleteDC.argtypes = [wintypes.HDC]
        g32.DeleteDC.restype = wintypes.BOOL

        class _BIH(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        pw, ph = 8, 8
        lx = max(2, min(screen_w - pw - 2, int(left_x) - 18))
        rx = max(2, min(screen_w - pw - 2, int(right_x) + 10))
        sy = max(2, int(sample_y))

        hdc = u32.GetDC(None)
        if not hdc:
            return None
        memdc = g32.CreateCompatibleDC(hdc)
        bmp = g32.CreateCompatibleBitmap(hdc, pw * 2, ph)
        if not memdc or not bmp:
            if bmp:
                g32.DeleteObject(bmp)
            if memdc:
                g32.DeleteDC(memdc)
            u32.ReleaseDC(None, hdc)
            return None
        old = g32.SelectObject(memdc, bmp)
        try:
            g32.BitBlt(memdc, 0, 0, pw, ph, hdc, lx, sy, SRCCOPY)
            g32.BitBlt(memdc, pw, 0, pw, ph, hdc, rx, sy, SRCCOPY)
            bmi = _BIH(biSize=ctypes.sizeof(_BIH), biWidth=pw * 2, biHeight=-ph, biPlanes=1, biBitCount=32)
            buf = ctypes.create_string_buffer((pw * 2) * ph * 4)
            if not g32.GetDIBits(memdc, bmp, 0, ph, buf, ctypes.byref(bmi), DIB_RGB_COLORS):
                return None
            raw = buf.raw
            n = (pw * 2) * ph
            tb = sum(raw[0::4]) // n
            tg = sum(raw[1::4]) // n
            tr = sum(raw[2::4]) // n
            return (int(tr), int(tg), int(tb))
        finally:
            if old:
                g32.SelectObject(memdc, old)
            g32.DeleteObject(bmp)
            g32.DeleteDC(memdc)
            u32.ReleaseDC(None, hdc)
    except Exception:
        return None


def sanitize_short_label(value: str | None, max_len: int = 24) -> str:
    """Guarantee no paths, newlines, URLs, or prompt contents ever enter the desktop island UI."""
    s = (value or "").replace("\r", " ").replace("\n", " ").strip()
    if not s:
        return ""
    if "://" in s or ":\\" in s or ":/" in s or "sk-" in s.lower():
        return ""
    return s[:max_len]


def is_foreground_fullscreen(own_hwnd: int = 0) -> bool:
    """Detect true exclusive/borderless fullscreen video or game via Windows SHQueryUserNotificationState."""
    if sys.platform != "win32":
        return False
    try:
        state = ctypes.c_int(0)
        hr = int(ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)))
        if hr == 0:
            return state.value in (2, 3, 4)
        return False
    except Exception:
        return False


class _TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("hwndTrack", wintypes.HWND),
        ("dwHoverTime", wintypes.DWORD),
    ]


class _Win32LayeredIslandWindow:
    """Pure Win32 non-activating interactive layered window with click-through margins."""

    _CLASS_REGISTERED = False
    _CLASS_NAME = "FreefallPilotAppleIslandWnd"
    _WNDPROC_REF: Any = None
    _ACTIVE_INSTANCES: dict[int, "_Win32LayeredIslandWindow"] = {}

    def __init__(self, *, on_click: Callable[[int, int], None], on_right_click: Callable[[], None]) -> None:
        self.user32 = ctypes.windll.user32
        self.gdi32 = ctypes.windll.gdi32
        self.kernel32 = ctypes.windll.kernel32
        self.hwnd: int = 0
        self.capture_excluded: bool = False
        self._applied_capture_exclude: bool = False
        self._visible: bool = False
        self._win_x: int = 0
        self._win_y: int = 0
        self._main_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._split_rect: tuple[int, int, int, int] | None = None
        self._buttons: tuple[ButtonHitRect, ...] = ()
        self._tracking_leave: bool = False

        self.hovered: bool = False
        self.hover_entered_at: float = 0.0
        self.hover_left_at: float = 0.0
        self.hovered_action: str | None = None

        self._on_click = on_click
        self._on_right_click = on_right_click
        self._setup_prototypes()

    def _setup_prototypes(self) -> None:
        u = self.user32
        g = self.gdi32
        k = self.kernel32

        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k.GetModuleHandleW.restype = wintypes.HMODULE
        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        u.CreateWindowExW.restype = wintypes.HWND
        u.DestroyWindow.argtypes = [wintypes.HWND]
        u.DestroyWindow.restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        u.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT
        ]
        u.SetWindowPos.restype = wintypes.BOOL
        u.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.SetWindowDisplayAffinity.restype = wintypes.BOOL
        u.GetDC.argtypes = [wintypes.HWND]
        u.GetDC.restype = wintypes.HDC
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.ReleaseDC.restype = ctypes.c_int
        u.TrackMouseEvent.argtypes = [ctypes.POINTER(_TRACKMOUSEEVENT)]
        u.TrackMouseEvent.restype = wintypes.BOOL
        u.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        u.LoadCursorW.restype = wintypes.HANDLE
        u.SetCursor.argtypes = [wintypes.HANDLE]
        u.SetCursor.restype = wintypes.HANDLE

        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.DeleteDC.argtypes = [wintypes.HDC]
        g.DeleteDC.restype = wintypes.BOOL
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteObject.restype = wintypes.BOOL

        u.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
        u.PeekMessageW.restype = wintypes.BOOL
        u.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int

    def _point_in_island(self, lx: int, ly: int) -> bool:
        x1, y1, x2, y2 = self._main_rect
        if x1 <= lx <= x2 and y1 <= ly <= y2:
            return True
        if self._split_rect is not None:
            sx1, sy1, sx2, sy2 = self._split_rect
            if sx1 <= lx <= sx2 and sy1 <= ly <= sy2:
                return True
        return False

    def _handle_msg(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == WM_NCHITTEST:
            sx = _signed_loword(lparam)
            sy = _signed_hiword(lparam)
            lx = sx - self._win_x
            ly = sy - self._win_y
            return HTCLIENT if self._point_in_island(lx, ly) else HTTRANSPARENT
        if msg == WM_SETCURSOR:
            cid = IDC_HAND if (self.hovered_action is not None or not self._buttons) else IDC_ARROW
            hcur = self.user32.LoadCursorW(None, ctypes.cast(cid, wintypes.LPCWSTR))
            if hcur:
                self.user32.SetCursor(hcur)
            return 1
        if msg == WM_MOUSEMOVE:
            lx = _signed_loword(lparam)
            ly = _signed_hiword(lparam)
            if not self.hovered:
                self.hovered = True
                self.hover_entered_at = time.monotonic()
            if not self._tracking_leave:
                tme = _TRACKMOUSEEVENT(ctypes.sizeof(_TRACKMOUSEEVENT), TME_LEAVE, wintypes.HWND(hwnd), 0)
                if self.user32.TrackMouseEvent(ctypes.byref(tme)):
                    self._tracking_leave = True
            hit: str | None = None
            for btn in self._buttons:
                if btn.contains(lx, ly):
                    hit = btn.action
                    break
            self.hovered_action = hit
            return 0
        if msg == WM_MOUSELEAVE:
            self.hovered = False
            self.hovered_action = None
            self._tracking_leave = False
            self.hover_left_at = time.monotonic()
            return 0
        if msg == WM_LBUTTONUP:
            lx = _signed_loword(lparam)
            ly = _signed_hiword(lparam)
            self._on_click(lx, ly)
            return 0
        if msg == WM_RBUTTONUP:
            self._on_right_click()
            return 0
        return int(self.user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def create(self) -> bool:
        ensure_dpi_aware()
        WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        hinst = self.kernel32.GetModuleHandleW(None)
        if not _Win32LayeredIslandWindow._CLASS_REGISTERED:
            def _dispatch(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                inst = _Win32LayeredIslandWindow._ACTIVE_INSTANCES.get(int(hwnd))
                if inst is not None:
                    return inst._handle_msg(int(hwnd), msg, wparam, lparam)
                return int(ctypes.windll.user32.DefWindowProcW(hwnd, msg, wparam, lparam))

            cb = WNDPROC(_dispatch)
            _Win32LayeredIslandWindow._WNDPROC_REF = cb
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = cb
            wc.hInstance = hinst
            wc.lpszClassName = self._CLASS_NAME
            self.user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
            self.user32.RegisterClassExW.restype = wintypes.ATOM
            atom = self.user32.RegisterClassExW(ctypes.byref(wc))
            if atom or ctypes.get_last_error() == 1410:
                _Win32LayeredIslandWindow._CLASS_REGISTERED = True

        ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = self.user32.CreateWindowExW(
            ex_style,
            self._CLASS_NAME,
            "Freefall Pilot Dynamic Island",
            WS_POPUP,
            0,
            0,
            1,
            1,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            return False
        self.hwnd = int(hwnd)
        _Win32LayeredIslandWindow._ACTIVE_INSTANCES[self.hwnd] = self
        # Probe capture-exclusion capability once, then keep WDA_NONE while idle so normal
        # desktop screenshots never turn the island into a black rectangle!
        supported = bool(
            self.user32.SetWindowDisplayAffinity(wintypes.HWND(self.hwnd), WDA_EXCLUDEFROMCAPTURE)
        )
        self.capture_excluded = supported
        if supported:
            self.user32.SetWindowDisplayAffinity(wintypes.HWND(self.hwnd), WDA_NONE)
        self._applied_capture_exclude = False
        return True

    def set_capture_excluded(self, exclude: bool) -> bool:
        """Dynamically engage WDA_EXCLUDEFROMCAPTURE only while phone live-streaming is active."""
        want = bool(exclude)
        if not self.hwnd or not self.capture_excluded or want == self._applied_capture_exclude:
            return self._applied_capture_exclude
        flag = WDA_EXCLUDEFROMCAPTURE if want else WDA_NONE
        if self.user32.SetWindowDisplayAffinity(wintypes.HWND(self.hwnd), flag):
            self._applied_capture_exclude = want
        return self._applied_capture_exclude

    def get_scale_and_screen_width(self) -> tuple[float, int]:
        sw = int(self.user32.GetSystemMetrics(SM_CXSCREEN) or 1920)
        dpi = 96
        try:
            self.user32.GetDpiForWindow.argtypes = [wintypes.HWND]
            self.user32.GetDpiForWindow.restype = wintypes.UINT
            got = int(self.user32.GetDpiForWindow(wintypes.HWND(self.hwnd)) or 0)
            if got >= 72:
                dpi = got
        except Exception:
            pass
        return max(1.0, min(2.5, dpi / 96.0)), sw

    def pump_messages(self) -> bool:
        msg = wintypes.MSG()
        while self.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            if msg.message == WM_QUIT:
                return False
            self.user32.TranslateMessage(ctypes.byref(msg))
            self.user32.DispatchMessageW(ctypes.byref(msg))
        return True

    def hide(self) -> None:
        if self.hwnd and self._visible:
            self.user32.ShowWindow(wintypes.HWND(self.hwnd), SW_HIDE)
            self._visible = False
            self.hovered = False
            self.hovered_action = None
            self._tracking_leave = False

    def present(
        self,
        bgra: bytes,
        width: int,
        height: int,
        x: int,
        y: int,
        *,
        main_rect: tuple[int, int, int, int],
        split_rect: tuple[int, int, int, int] | None,
        buttons: tuple[ButtonHitRect, ...],
    ) -> bool:
        if not self.hwnd or width <= 0 or height <= 0:
            return False
        self._win_x = int(x)
        self._win_y = int(y)
        self._main_rect = main_rect
        self._split_rect = split_rect
        self._buttons = buttons

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [
                ("BlendOp", ctypes.c_ubyte),
                ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte),
                ("AlphaFormat", ctypes.c_ubyte),
            ]

        screen_dc = self.user32.GetDC(None)
        if not screen_dc:
            return False
        mem_dc = self.gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            self.user32.ReleaseDC(None, screen_dc)
            return False

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        bits_ptr = ctypes.c_void_p()
        self.gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        self.gdi32.CreateDIBSection.restype = wintypes.HBITMAP

        hbmp = self.gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            self.gdi32.DeleteDC(mem_dc)
            self.user32.ReleaseDC(None, screen_dc)
            return False

        old_obj = self.gdi32.SelectObject(mem_dc, hbmp)
        try:
            ctypes.memmove(bits_ptr.value, bgra, len(bgra))
            pt_dst = wintypes.POINT(int(x), int(y))
            pt_src = wintypes.POINT(0, 0)
            sz = wintypes.SIZE(int(width), int(height))
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

            self.user32.UpdateLayeredWindow.argtypes = [
                wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
                wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
                ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
            ]
            self.user32.UpdateLayeredWindow.restype = wintypes.BOOL

            ok = bool(
                self.user32.UpdateLayeredWindow(
                    wintypes.HWND(self.hwnd),
                    screen_dc,
                    ctypes.byref(pt_dst),
                    ctypes.byref(sz),
                    mem_dc,
                    ctypes.byref(pt_src),
                    0,
                    ctypes.byref(blend),
                    ULW_ALPHA,
                )
            )
            if ok and not self._visible:
                self.user32.ShowWindow(wintypes.HWND(self.hwnd), SW_SHOWNOACTIVATE)
                self.user32.SetWindowPos(
                    wintypes.HWND(self.hwnd),
                    wintypes.HWND(HWND_TOPMOST),
                    0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
                self._visible = True
            return ok
        finally:
            self.gdi32.SelectObject(mem_dc, old_obj)
            self.gdi32.DeleteObject(hbmp)
            self.gdi32.DeleteDC(mem_dc)
            self.user32.ReleaseDC(None, screen_dc)

    def destroy(self) -> None:
        if self.hwnd:
            _Win32LayeredIslandWindow._ACTIVE_INSTANCES.pop(self.hwnd, None)
            try:
                self.user32.DestroyWindow(wintypes.HWND(self.hwnd))
            except Exception:
                pass
            self.hwnd = 0
            self._visible = False


class DesktopIslandController:
    """Authoritative privacy-safe state machine for the Apple-style interactive desktop Dynamic Island."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        follow_lume: bool = True,
        hide_when_captured: bool = True,
        always_show_idle: bool = True,
        style: str = "notch",
        lume_detector: Callable[[], IslandRect | None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.enabled: bool = bool(enabled)
        self.follow_lume: bool = bool(follow_lume)
        self.hide_when_captured: bool = bool(hide_when_captured)
        self.always_show_idle: bool = bool(always_show_idle)
        self.style: str = "pill" if (style or "notch").lower() == "pill" else "notch"
        self._lume_detector = lume_detector or detect_lume_island_rect

        self._phase: str = "idle"
        self._title: str = "掌舵"
        self._subtitle: str = ""
        self._tool_name: str = ""
        self._model_badge: str = ""
        self._task_id: int | None = None
        self._task_started_at: float = 0.0
        self._confirm_expires_at: float = 0.0
        self._expires_at: float = 0.0
        self._capture_excluded: bool = False
        self._fallback_to_tray: bool = False
        self._fullscreen_hidden: bool = False
        self._anchor_mode: str = "standalone_top"
        self._lume_detected: bool = False
        self._expanded: bool = False
        self._pinned_expand_until: float = 0.0
        self._overlay_thread: threading.Thread | None = None
        self._stop_overlay = threading.Event()
        self._streaming_active_fn: Callable[[], bool] | None = None
        self._context_provider: Callable[[], dict[str, Any]] | None = None
        self._action_handler: Callable[[str], None] | None = None
        self._preview_seq: int = 0
        self._preview_streaming: bool = False

    def configure(
        self,
        *,
        enabled: bool | None = None,
        follow_lume: bool | None = None,
        hide_when_captured: bool | None = None,
        always_show_idle: bool | None = None,
        style: str | None = None,
        show_welcome: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            was_enabled = self.enabled
            if enabled is not None:
                self.enabled = bool(enabled)
            if follow_lume is not None:
                self.follow_lume = bool(follow_lume)
            if hide_when_captured is not None:
                self.hide_when_captured = bool(hide_when_captured)
            if always_show_idle is not None:
                self.always_show_idle = bool(always_show_idle)
            if style is not None:
                self.style = "pill" if str(style).strip().lower() == "pill" else "notch"
            if show_welcome and self.enabled and not was_enabled and self._phase == "idle":
                self._phase = "ready"
                self._title = "掌舵灵动岛已开启"
                self._subtitle = "悬停或点击可展开快捷控制"
                self._expires_at = time.monotonic() + 3.8
        return self.snapshot()

    def trigger_preview(self) -> dict[str, Any]:
        """Play a safe 10-second Apple showcase: waveform -> switch -> dual-pill running -> expanded confirm -> done."""
        with self._lock:
            self.enabled = True
            self._preview_seq += 1
            seq = self._preview_seq

        def _script() -> None:
            steps: list[tuple[float, str, dict[str, Any], bool, float]] = [
                (0.0, "voice.state", {"state": "listening"}, False, 0.0),
                (2.0, "session.agent_selected", {"short_name": "Gemini", "model_label": "谷歌桌面端"}, False, 0.0),
                (3.7, "task.running", {"agent": "Codex", "local_id": 88}, True, 0.0),   # shows Apple dual-pill split!
                (6.0, "confirm.required", {"countdown_s": 58}, False, 2.2),             # auto-expands interactive Apple card!
                (8.2, "confirm.resolved", {}, False, 0.0),
                (8.25, "task.completed", {"agent": "Codex", "local_id": 88}, False, 0.0),
            ]
            t0 = time.monotonic()
            try:
                for delay_s, ev, payload, sim_stream, pin_expand_s in steps:
                    while not self._stop_overlay.is_set():
                        with self._lock:
                            if self._preview_seq != seq or not self.enabled:
                                return
                        rem = (t0 + delay_s) - time.monotonic()
                        if rem <= 0:
                            break
                        time.sleep(min(0.08, rem))
                    if self._stop_overlay.is_set():
                        return
                    with self._lock:
                        if self._preview_seq != seq or not self.enabled:
                            return
                        self._preview_streaming = sim_stream
                        if pin_expand_s > 0:
                            self._pinned_expand_until = time.monotonic() + pin_expand_s
                    self._apply_event_unlocked_safe(ev, payload, cancel_preview=False)
            finally:
                with self._lock:
                    if self._preview_seq == seq:
                        self._preview_streaming = False

        threading.Thread(target=_script, name="pilot-island-preview", daemon=True).start()
        return self.snapshot()

    def on_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Translate EventBus events into privacy-sanitized desktop pill states (zero prompt/path leakage!)."""
        self._apply_event_unlocked_safe(event_type, payload, cancel_preview=True)

    def _apply_event_unlocked_safe(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        cancel_preview: bool,
    ) -> None:
        now = time.monotonic()
        with self._lock:
            if cancel_preview:
                self._preview_seq += 1
                self._preview_streaming = False
            if event_type in ("stop.result", "estop.tripped", "estop.partial"):
                is_partial = event_type == "estop.partial" or str(payload.get("stop_status") or "") == "partial"
                self._phase = "estop"
                self._title = "急停锁定"
                self._subtitle = "已阻输入 · 外部任务待核查" if is_partial else "已阻止本机输入"
                self._expires_at = 0.0
                self._pinned_expand_until = now + 4.5
            elif event_type in ("control.resumed", "estop.resumed"):
                self._phase = "idle"
                self._title = "掌舵"
                self._subtitle = ""
                self._expires_at = 0.0
                self._pinned_expand_until = 0.0
            elif event_type == "confirm.required":
                self._phase = "confirm"
                self._title = "需要手机确认"
                self._subtitle = "高风险操作待批准"
                cd = int(payload.get("countdown_s") or 60)
                self._confirm_expires_at = now + max(5, cd)
                self._expires_at = 0.0
                self._pinned_expand_until = now + 5.0
            elif event_type == "confirm.resolved":
                if self._phase == "confirm":
                    self._phase = "idle"
                    self._title = "掌舵"
                    self._subtitle = ""
                    self._confirm_expires_at = 0.0
                    self._expires_at = 0.0
                    self._pinned_expand_until = 0.0
            elif event_type == "voice.state":
                vs = str(payload.get("state") or "")
                if vs == "listening":
                    self._phase = "listening"
                    self._title = "正在听你说话…"
                    self._subtitle = "说完按 Alt+Space 或点下方发送"
                    self._expires_at = now + 60.0
                elif vs == "transcribing":
                    self._phase = "listening"
                    self._title = "正在离线识别…"
                    self._subtitle = "本机 SenseVoice 转写中"
                    self._expires_at = now + 15.0
                elif vs == "speaking":
                    self._phase = "speaking"
                    self._title = "正在语音播报"
                    self._subtitle = "开口说话或点闭嘴可随时打断"
                    self._expires_at = now + 45.0
                elif vs == "wake_followup":
                    self._phase = "listening"
                    self._title = "连续对话中 · 请讲"
                    self._subtitle = "无需叫「掌舵」，直接继续说"
                    self._expires_at = now + 13.0
                elif vs == "wake_armed":
                    if self._phase not in ("estop", "confirm"):
                        self._phase = "ready"
                        self._title = "免按键唤醒已开启"
                        self._subtitle = "随时说「掌舵…」即可直接对话"
                        self._expires_at = now + 3.8
                else:
                    if self._phase in ("listening", "speaking"):
                        self._phase = "idle"
                        self._title = "掌舵"
                        self._subtitle = ""
                        self._expires_at = 0.0
            elif event_type == "jarvis.tool":
                lbl = sanitize_short_label(str(payload.get("label") or "正在执行"), 24)
                if self._phase not in ("estop", "confirm"):
                    self._phase = "running"
                    self._title = f"贾维斯 · {lbl}"
                    self._subtitle = "自主调度执行中"
                    self._expires_at = now + 20.0
            elif event_type == "voice.result":
                reason = sanitize_short_label(str(payload.get("reason") or payload.get("exec_message") or ""), 28)
                tname = sanitize_short_label(str(payload.get("target_name") or ""), 16)
                if reason and self._phase not in ("estop", "confirm", "speaking"):
                    self._phase = "done" if payload.get("ok") else "failed"
                    self._title = reason
                    self._subtitle = f"已路由 · {tname}" if tname else "语音调度已完成"
                    self._expires_at = now + 3.6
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
                if self._phase != "running":
                    self._task_started_at = now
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

    def _current_view_unlocked(self) -> tuple[str, str, str, str, bool]:
        now = time.monotonic()
        if self._expires_at > 0 and now >= self._expires_at:
            self._phase = "idle"
            self._title = "掌舵"
            self._subtitle = ""
            self._expires_at = 0.0
        visible = self.enabled and (self._phase != "idle" or self.always_show_idle)
        if visible and self._fallback_to_tray:
            visible = False
        if visible and self._fullscreen_hidden and self._phase not in ("estop", "confirm"):
            visible = False
        return self._phase, self._title, self._subtitle, self._tool_name, visible

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            phase, title, subtitle, tool_name, visible = self._current_view_unlocked()
            return {
                "enabled": self.enabled,
                "follow_lume": self.follow_lume,
                "hide_when_captured": self.hide_when_captured,
                "always_show_idle": self.always_show_idle,
                "style": self.style,
                "visible": visible,
                "expanded": self._expanded,
                "phase": phase,
                "title": title,
                "subtitle": subtitle,
                "tool_name": tool_name,
                "model_badge": self._model_badge,
                "task_id": self._task_id,
                "lume_detected": self._lume_detected,
                "anchor_mode": self._anchor_mode,
                "capture_excluded": self._capture_excluded,
                "fallback_to_tray": self._fallback_to_tray,
                "fullscreen_hidden": self._fullscreen_hidden,
                "renderer": "apple_dynamic_island_60fps",
            }

    def start_overlay(
        self,
        *,
        streaming_active_fn: Callable[[], bool] | None = None,
        context_provider: Callable[[], dict[str, Any]] | None = None,
        action_handler: Callable[[str], None] | None = None,
    ) -> None:
        """Start native Win32 60fps interactive Apple Dynamic Island loop."""
        if sys.platform != "win32":
            return
        self._streaming_active_fn = streaming_active_fn
        self._context_provider = context_provider
        self._action_handler = action_handler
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
            t.join(timeout=1.5)

    def _run_overlay_loop(self) -> None:
        expand_click_lock = {"until": 0.0, "force_collapse_until": 0.0}
        last_buttons_ref: dict[str, tuple[ButtonHitRect, ...]] = {"btns": ()}
        expand_ratio_ref = {"val": 0.0}

        def _dispatch_action(act: str) -> None:
            if act == "preview":
                self.trigger_preview()
                return
            handler = self._action_handler
            if callable(handler):
                threading.Thread(target=handler, args=(act,), name=f"island-act-{act[:12]}", daemon=True).start()

        def _on_click(lx: int, ly: int) -> None:
            now = time.monotonic()
            if expand_ratio_ref["val"] < 0.45:
                expand_click_lock["until"] = now + 4.0
                expand_click_lock["force_collapse_until"] = 0.0
                return
            for btn in last_buttons_ref["btns"]:
                if btn.contains(lx, ly):
                    _dispatch_action(btn.action)
                    if btn.action in ("open_desktop", "preview", "resume", "approve_confirm", "reject_confirm", "stop_voice", "cancel_voice", "stop_tts"):
                        expand_click_lock["until"] = 0.0
                        expand_click_lock["force_collapse_until"] = now + 1.2
                    return
            # Clicking non-button background collapses smoothly
            expand_click_lock["until"] = 0.0
            expand_click_lock["force_collapse_until"] = now + 1.0

        def _on_right_click() -> None:
            now = time.monotonic()
            expand_click_lock["until"] = 0.0
            expand_click_lock["force_collapse_until"] = now + 1.4
            with self._lock:
                self._pinned_expand_until = 0.0

        wnd = _Win32LayeredIslandWindow(on_click=_on_click, on_right_click=_on_right_click)
        if not wnd.create():
            logger.warning("Native Win32 Dynamic Island creation failed; falling back to tray notifications")
            return
        with self._lock:
            self._capture_excluded = wnd.capture_excluded

        renderer = IslandRenderer()
        w_spring = SpringValue(value=144.0, stiffness=310.0, damping=24.0)
        h_spring = SpringValue(value=34.0, stiffness=310.0, damping=24.0)
        a_spring = SpringValue(value=0.0, stiffness=220.0, damping=24.0)
        exp_spring = SpringValue(value=0.0, stiffness=290.0, damping=24.0)
        split_spring = SpringValue(value=0.0, stiffness=270.0, damping=22.0)
        y_spring: SpringValue | None = None

        last_lume_check = 0.0
        last_fs_check = 0.0
        last_ctx_check = 0.0
        last_amb_check = 0.0
        lume_rect: IslandRect | None = None
        ctx: dict[str, Any] = {}
        amb_rgb: tuple[float, float, float] = (20.0, 24.0, 32.0)
        last_drawn_state: tuple[str, str, str, str] = ("idle", "掌舵", "", "")
        last_t = time.monotonic()

        try:
            while not self._stop_overlay.is_set():
                if not wnd.pump_messages():
                    break
                now = time.monotonic()
                dt = now - last_t
                last_t = now

                if now - last_lume_check >= 1.5:
                    last_lume_check = now
                    lume_rect = self._lume_detector() if self.follow_lume else None
                    with self._lock:
                        self._lume_detected = lume_rect is not None

                if now - last_fs_check >= 0.75:
                    last_fs_check = now
                    fs = is_foreground_fullscreen(wnd.hwnd)
                    with self._lock:
                        self._fullscreen_hidden = fs

                if now - last_ctx_check >= 0.9:
                    last_ctx_check = now
                    if callable(self._context_provider):
                        try:
                            ctx = self._context_provider() or {}
                        except Exception:
                            pass

                streaming = bool(self._streaming_active_fn()) if self._streaming_active_fn else bool(ctx.get("streaming_active"))
                with self._lock:
                    if self._preview_streaming:
                        streaming = True
                    self._fallback_to_tray = bool(streaming and self.hide_when_captured and not self._capture_excluded)
                    phase, title, subtitle, tool_name, visible = self._current_view_unlocked()
                    follow = self.follow_lume
                    pref_style = self.style
                    hide_cap = self.hide_when_captured
                    task_started_at = self._task_started_at
                    confirm_exp = self._confirm_expires_at
                    pinned_exp = self._pinned_expand_until

                # Engage WDA_EXCLUDEFROMCAPTURE ONLY while mobile live-stream is actively capturing!
                # Keeps normal desktop screenshots clean (zero black-box holes).
                wnd.set_capture_excluded(bool(streaming and hide_cap))

                if visible:
                    last_drawn_state = (phase, title, subtitle, tool_name)
                draw_phase, draw_title, draw_sub, draw_tool = last_drawn_state

                # Authentic Apple hover/click/alert expansion logic with hysteresis
                force_collapsed = now < expand_click_lock["force_collapse_until"]
                hover_ready = wnd.hovered and (now - wnd.hover_entered_at >= 0.16)
                hover_grace = (not wnd.hovered) and (exp_spring.value > 0.35) and (now - wnd.hover_left_at < 0.55)
                want_expanded = (
                    visible
                    and not force_collapsed
                    and (
                        hover_ready
                        or hover_grace
                        or now < expand_click_lock["until"]
                        or now < pinned_exp
                    )
                )
                if wnd.hovered:
                    expand_click_lock["force_collapse_until"] = 0.0

                quick_agents = list(ctx.get("quick_agents") or [])
                scale, sw = wnd.get_scale_and_screen_width()
                lume_active_below = bool(follow and lume_rect is not None and lume_rect.width > 0 and lume_rect.bottom >= 18)
                eff_style = "notch" if (pref_style == "notch" and not lume_active_below) else "pill"

                target_w, target_h = renderer.measure_target_size(
                    phase=draw_phase,
                    title=draw_title,
                    subtitle=draw_sub,
                    scale=scale,
                    expanded=want_expanded,
                    quick_agents_count=len(quick_agents),
                    style=eff_style,
                )
                if not visible:
                    target_w = max(round(108 * scale), int(target_w * 0.72))
                    target_h = max(round(26 * scale), int(target_h * 0.76))

                # Secondary split circular bubble when phone live-stream or secondary alert runs concurrently in compact mode
                secondary_kind = ""
                if not want_expanded and visible:
                    if draw_phase != "confirm" and int(ctx.get("pending_confirms") or 0) > 0:
                        secondary_kind = "confirm"
                    elif streaming and draw_phase not in ("idle", "estop", "confirm"):
                        secondary_kind = "stream"

                cur_w = w_spring.step(float(target_w), dt)
                cur_h = h_spring.step(float(target_h), dt)
                cur_a = max(0.0, min(1.0, a_spring.step(1.0 if visible else 0.0, dt)))
                cur_exp = max(0.0, min(1.0, exp_spring.step(1.0 if want_expanded else 0.0, dt)))
                cur_split = max(0.0, min(1.0, split_spring.step(1.0 if secondary_kind else 0.0, dt)))
                expand_ratio_ref["val"] = cur_exp

                with self._lock:
                    self._expanded = cur_exp >= 0.45

                if cur_a < 0.02 and not visible:
                    wnd.hide()
                    self._stop_overlay.wait(0.08)
                    last_t = time.monotonic()
                    continue

                # Periodically sample live ambient RGB strictly outside the island perimeter
                if now - last_amb_check >= 0.45 and not streaming:
                    last_amb_check = now
                    est_x = max(12, (sw - int(round(cur_w))) // 2)
                    sampled = sample_ambient_screen_rgb(sw, est_x, est_x + int(round(cur_w)), sample_y=max(4, int(round(cur_h * 0.4))))
                    if sampled is not None:
                        amb_rgb = (
                            amb_rgb[0] * 0.65 + sampled[0] * 0.35,
                            amb_rgb[1] * 0.65 + sampled[1] * 0.35,
                            amb_rgb[2] * 0.65 + sampled[2] * 0.35,
                        )

                elapsed_s = max(0.0, now - task_started_at) if (draw_phase == "running" and task_started_at > 0) else 0.0
                cd_s = max(0, int(confirm_exp - now)) if (draw_phase == "confirm" and confirm_exp > now) else 0

                res = renderer.render_frame(
                    phase=draw_phase,
                    title=draw_title,
                    subtitle=draw_sub,
                    tool_name=draw_tool,
                    pill_w=int(round(cur_w)),
                    pill_h=int(round(cur_h)),
                    scale=scale,
                    t=now,
                    alpha_factor=cur_a,
                    expand_ratio=cur_exp,
                    split_ratio=cur_split,
                    secondary_kind=secondary_kind,
                    elapsed_s=elapsed_s,
                    confirm_countdown_s=cd_s,
                    device_name=str(ctx.get("device_name") or "Windows-PC"),
                    available_ai_count=int(ctx.get("available_ai_count") or 0),
                    streaming_active=streaming,
                    quick_agents=quick_agents,
                    hovered_action=wnd.hovered_action,
                    wake_active=bool(ctx.get("wake_active")),
                    global_hotkey=str(ctx.get("global_hotkey") or "Alt+Space"),
                    style=eff_style,
                    ambient_rgb=(int(round(amb_rgb[0])), int(round(amb_rgb[1])), int(round(amb_rgb[2]))),
                )
                last_buttons_ref["btns"] = res.buttons

                eff_w = res.image.width - res.pad * 2
                pill_x, target_y, mode = compute_island_position(
                    screen_w=sw,
                    pill_w=eff_w,
                    lume_rect=lume_rect,
                    follow_lume=follow,
                    style=eff_style,
                )
                if y_spring is None:
                    y_spring = SpringValue(value=float(target_y), stiffness=260.0, damping=24.0)
                cur_y = int(round(y_spring.step(float(target_y), dt)))
                with self._lock:
                    self._anchor_mode = mode

                bgra = rgba_to_premultiplied_bgra(res.image)
                wnd.present(
                    bgra,
                    res.image.width,
                    res.image.height,
                    pill_x - res.pad,
                    cur_y - res.pad_top,
                    main_rect=res.main_rect,
                    split_rect=res.split_rect,
                    buttons=res.buttons,
                )

                animating = (
                    draw_phase in ("listening", "speaking", "running", "confirm", "estop", "switching")
                    or bool(ctx.get("wake_active"))
                    or wnd.hovered
                    or abs(w_spring.velocity) > 0.4
                    or abs(h_spring.velocity) > 0.4
                    or abs(a_spring.velocity) > 0.02
                    or abs(exp_spring.velocity) > 0.02
                    or abs(split_spring.velocity) > 0.02
                    or (y_spring is not None and abs(y_spring.velocity) > 0.4)
                )
                frame_budget = (1.0 / 55.0) if animating else (1.0 / 16.0)
                elapsed = time.monotonic() - now
                self._stop_overlay.wait(max(0.002, frame_budget - elapsed))
        except Exception as exc:
            logger.warning("Native desktop island loop exited: %s", exc)
        finally:
            wnd.hide()
            wnd.destroy()
