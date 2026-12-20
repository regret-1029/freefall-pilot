"""DPI-aware Windows screen/window capture, enumeration, focus, and CF_HDROP clipboard helpers."""

from __future__ import annotations

import ctypes
import io
import struct
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

_DPI_INIT = False


def ensure_dpi_aware() -> None:
    global _DPI_INIT
    if _DPI_INIT or sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    _DPI_INIT = True


@dataclass(frozen=True)
class CapturedFrame:
    seq: int
    ts: float
    jpeg: bytes
    width: int
    height: int
    display_id: int
    screen_left: int
    screen_top: int
    screen_width: int
    screen_height: int
    target_hwnd: int | None = None
    cursor_x: int | None = None
    cursor_y: int | None = None


def get_cursor_pos() -> tuple[int, int] | None:
    """Return physical desktop (x, y) of the current Windows mouse cursor."""
    if sys.platform != "win32":
        return None
    ensure_dpi_aware()
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def _get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return (left, top, right, bottom) using DWM extended frame bounds when available."""
    if sys.platform != "win32" or not hwnd:
        return None
    ensure_dpi_aware()
    rect = wintypes.RECT()
    DWMWA_EXTENDED_FRAME_BOUNDS = 9
    try:
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        pass
    if ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        if rect.right > rect.left and rect.bottom > rect.top:
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    return None


def _is_window_cloaked(hwnd: int) -> bool:
    if sys.platform != "win32":
        return False
    DWMWA_CLOAKED = 14
    cloaked = wintypes.DWORD(0)
    try:
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_CLOAKED),
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def _window_process_name(hwnd: int) -> str:
    if sys.platform != "win32":
        return ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return ""
    hproc = kernel32.OpenProcess(0x1000, False, pid.value)
    if not hproc:
        return ""
    try:
        size = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name.lower()
    finally:
        kernel32.CloseHandle(hproc)
    return ""


def list_visible_windows() -> list[dict[str, Any]]:
    """Enumerate visible user top-level Windows for window viewport switching."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    user32 = ctypes.windll.user32
    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    out: list[dict[str, Any]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    skip_procs = {"textinputhost.exe", "shellexperiencehost.exe", "searchhost.exe", "startmenuexperiencehost.exe"}
    skip_titles = {"program manager", "windows input experience", "default ime"}
    skip_title_prefixes = ("cua.agentcursoroverlay",)

    def _cb(hwnd: int, _lp: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if _is_window_cloaked(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title.lower() in skip_titles or title.lower().startswith(skip_title_prefixes):
            return True
        minimized = bool(user32.IsIconic(hwnd))
        rect = _get_window_rect(hwnd)
        w = (rect[2] - rect[0]) if rect else 0
        h = (rect[3] - rect[1]) if rect else 0
        if not minimized and (w < 160 or h < 100):
            return True
        proc = _window_process_name(hwnd)
        if proc in skip_procs:
            return True
        out.append({
            "hwnd": int(hwnd),
            "title": title[:80],
            "process": proc,
            "left": rect[0] if rect else 0,
            "top": rect[1] if rect else 0,
            "width": w,
            "height": h,
            "minimized": minimized,
            "foreground": int(hwnd) == fg_hwnd,
        })
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    out.sort(key=lambda item: (not item["foreground"], item["minimized"], item["title"].lower()))
    return out[:25]


def focus_window_by_hwnd(hwnd: int) -> tuple[bool, str]:
    """Bring a specific window handle to foreground cleanly."""
    if sys.platform != "win32" or not hwnd:
        return False, ""
    user32 = ctypes.windll.user32
    if not user32.IsWindow(wintypes.HWND(hwnd)):
        return False, ""
    length = user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
        title = buf.value.strip()
    try:
        if user32.IsIconic(wintypes.HWND(hwnd)):
            user32.ShowWindow(wintypes.HWND(hwnd), 9)  # SW_RESTORE
        fg = user32.GetForegroundWindow()
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        if fg_tid and fg_tid != cur_tid:
            user32.AttachThreadInput(fg_tid, cur_tid, True)
        try:
            user32.BringWindowToTop(wintypes.HWND(hwnd))
            user32.SetForegroundWindow(wintypes.HWND(hwnd))
        finally:
            if fg_tid and fg_tid != cur_tid:
                user32.AttachThreadInput(fg_tid, cur_tid, False)
        return True, title
    except Exception:
        return False, title


def set_clipboard_files(paths: list[Path]) -> bool:
    """Write file paths to Windows clipboard as CF_HDROP so Ctrl+V pastes files/photos into any app."""
    if sys.platform != "win32" or not paths:
        return False
    CF_HDROP = 15
    GMEM_MOVEABLE = 0x0002
    GMEM_ZEROINIT = 0x0040

    # DROPFILES struct (20 bytes): DWORD pFiles=20, POINT pt(0,0), BOOL fNC=0, BOOL fWide=1
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    files_blob = ("\0".join(str(p.resolve()) for p in paths) + "\0\0").encode("utf-16-le")
    raw = header + files_blob

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    for _ in range(5):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        return False
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(raw))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, raw, len(raw))
        finally:
            kernel32.GlobalUnlock(hmem)
        return bool(user32.SetClipboardData(CF_HDROP, hmem))
    finally:
        user32.CloseClipboard()


def _draw_cursor_on_image(
    img: Image.Image,
    cx_screen: int,
    cy_screen: int,
    region_left: int,
    region_top: int,
    region_w: int,
    region_h: int,
) -> None:
    """Draw a high-contrast virtual mouse pointer onto the captured frame."""
    if region_w <= 0 or region_h <= 0:
        return
    if not (region_left <= cx_screen < region_left + region_w and region_top <= cy_screen < region_top + region_h):
        return
    px = (cx_screen - region_left) * img.width / float(region_w)
    py = (cy_screen - region_top) * img.height / float(region_h)
    s = max(0.85, min(1.6, img.width / 1000.0))
    draw = ImageDraw.Draw(img)
    r = 6 * s
    draw.ellipse((px - r, py - r, px + r, py + r), outline=(16, 185, 129), width=max(1, int(round(2 * s))))
    pts = [
        (px, py),
        (px, py + 18 * s),
        (px + 4.5 * s, py + 13.8 * s),
        (px + 8.5 * s, py + 21 * s),
        (px + 11.2 * s, py + 19.6 * s),
        (px + 7.2 * s, py + 12.5 * s),
        (px + 13 * s, py + 12.5 * s),
    ]
    draw.polygon(pts, fill=(255, 255, 255), outline=(11, 11, 12))


def get_primary_display_geometry() -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the primary display in physical pixels."""
    ensure_dpi_aware()
    if sys.platform != "win32":
        return 0, 0, 1920, 1080
    try:
        import mss

        with mss.MSS() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            return int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"])
    except Exception:
        user32 = ctypes.windll.user32
        return 0, 0, int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def capture_screen_jpeg(
    seq: int,
    *,
    max_edge: int = 1280,
    jpeg_quality: int = 60,
    display_index: int = 1,
    target_hwnd: int | None = None,
    draw_cursor: bool = True,
) -> CapturedFrame | None:
    """Capture primary monitor or a specific top-level window region with live virtual cursor.

    When `target_hwnd` is specified and the window is closed, minimized, invisible, or cannot be
    located cleanly, returns `None` instead of silently expanding capture to the full desktop.
    """
    ensure_dpi_aware()
    ts = time.monotonic()
    left, top, sw, sh = 0, 0, 1920, 1080
    used_hwnd: int | None = None
    img: Image.Image

    if target_hwnd is not None:
        if sys.platform != "win32":
            return None
        user32 = ctypes.windll.user32
        if (
            not user32.IsWindow(wintypes.HWND(target_hwnd))
            or not user32.IsWindowVisible(wintypes.HWND(target_hwnd))
            or user32.IsIconic(wintypes.HWND(target_hwnd))
        ):
            return None

    try:
        import mss

        with mss.MSS() as sct:
            idx = display_index if display_index < len(sct.monitors) else 0
            mon = sct.monitors[idx]
            grab_box = dict(mon)
            if target_hwnd is not None:
                rect = _get_window_rect(target_hwnd)
                if not rect:
                    return None
                vmon = sct.monitors[0]
                vl, vt = int(vmon["left"]), int(vmon["top"])
                vr, vb = vl + int(vmon["width"]), vt + int(vmon["height"])
                rl = max(vl, rect[0])
                rt = max(vt, rect[1])
                rr = min(vr, rect[2])
                rb = min(vb, rect[3])
                if rr - rl < 120 or rb - rt < 80:
                    return None
                grab_box = {"left": rl, "top": rt, "width": rr - rl, "height": rb - rt}
                used_hwnd = target_hwnd
            left, top, sw, sh = int(grab_box["left"]), int(grab_box["top"]), int(grab_box["width"]), int(grab_box["height"])
            raw = sct.grab(grab_box)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception:
        if target_hwnd is not None:
            return None
        from PIL import ImageGrab

        img = ImageGrab.grab().convert("RGB")
        sw, sh = img.size

    w, h = img.size
    if max(w, h) > max_edge > 0:
        scale = max_edge / float(max(w, h))
        nw = max(2, int(round(w * scale)))
        nh = max(2, int(round(h * scale)))
        img = img.resize((nw, nh), Image.Resampling.BILINEAR)
        w, h = nw, nh

    cursor = get_cursor_pos() if draw_cursor else None
    if cursor is not None:
        _draw_cursor_on_image(img, cursor[0], cursor[1], left, top, sw, sh)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=max(20, min(95, jpeg_quality)), optimize=False)
    return CapturedFrame(
        seq=seq,
        ts=ts,
        jpeg=buf.getvalue(),
        width=w,
        height=h,
        display_id=display_index,
        screen_left=left,
        screen_top=top,
        screen_width=sw,
        screen_height=sh,
        target_hwnd=used_hwnd,
        cursor_x=cursor[0] if cursor else None,
        cursor_y=cursor[1] if cursor else None,
    )


def normalize_virtual_screen(x: float, y: float, vleft: int, vtop: int, vw: int, vh: int) -> tuple[int, int]:
    """Map physical desktop coordinates to SendInput ABSOLUTE 0..65535 range."""
    def axis(val: float, origin: int, span: int) -> int:
        if span <= 1:
            return 0
        return max(0, min(65535, int(round((val - origin) * 65535 / (span - 1)))))

    return axis(x, vleft, vw), axis(y, vtop, vh)


def frame_px_to_screen(x: float, y: float, frame: CapturedFrame) -> tuple[float, float]:
    """Map JPEG pixel coords to physical desktop pixel coords (exact Freefall Mapping formula)."""
    cx = min(max(x, 0.0), max(0, frame.width - 1))
    cy = min(max(y, 0.0), max(0, frame.height - 1))
    gx = frame.screen_left + (cx + 0.5) * frame.screen_width / max(1, frame.width)
    gy = frame.screen_top + (cy + 0.5) * frame.screen_height / max(1, frame.height)
    return gx, gy
