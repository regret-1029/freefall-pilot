"""DPI-aware Windows screen/window capture, enumeration, focus, and CF_HDROP clipboard helpers."""

from __future__ import annotations

import ctypes
import io
import os
import struct
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

_DPI_INIT = False
_TLS = threading.local()


class _BITMAPINFOHEADER(ctypes.Structure):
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


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


_GDI_CONFIGURED = False


def _configure_gdi() -> None:
    global _GDI_CONFIGURED
    if _GDI_CONFIGURED or sys.platform != "win32":
        return
    u = ctypes.windll.user32
    g = ctypes.windll.gdi32
    u.GetDC.argtypes = [wintypes.HWND]
    u.GetDC.restype = wintypes.HDC
    u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u.ReleaseDC.restype = ctypes.c_int
    g.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g.CreateCompatibleDC.restype = wintypes.HDC
    g.DeleteDC.argtypes = [wintypes.HDC]
    g.DeleteDC.restype = wintypes.BOOL
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g.SelectObject.restype = wintypes.HGDIOBJ
    g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g.DeleteObject.restype = wintypes.BOOL
    g.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
    g.SetStretchBltMode.restype = ctypes.c_int
    g.StretchBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.DWORD,
    ]
    g.StretchBlt.restype = wintypes.BOOL
    g.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    g.CreateDIBSection.restype = wintypes.HBITMAP
    _GDI_CONFIGURED = True


class _FastGdiCapturer:
    """Thread-local reusable Win32 StretchBlt DIB capturer (~32-38ms for 2560x1600 -> 960x600)."""

    def __init__(self) -> None:
        self._hdc_src: Any = None
        self._hdc_mem: Any = None
        self._hbmp: Any = None
        self._old: Any = None
        self._bits: int = 0
        self._w: int = 0
        self._h: int = 0

    def _ensure_dib(self, dw: int, dh: int) -> bool:
        _configure_gdi()
        u = ctypes.windll.user32
        g = ctypes.windll.gdi32
        if self._hdc_src is None:
            self._hdc_src = u.GetDC(None)
            if not self._hdc_src:
                return False
            self._hdc_mem = g.CreateCompatibleDC(self._hdc_src)
            if not self._hdc_mem:
                u.ReleaseDC(None, self._hdc_src)
                self._hdc_src = None
                return False
            g.SetStretchBltMode(self._hdc_mem, 3)  # COLORONCOLOR (fast hardware/GDI scaling)
        if self._w == dw and self._h == dh and self._hbmp and self._bits:
            return True
        if self._hbmp:
            if self._old:
                g.SelectObject(self._hdc_mem, self._old)
            g.DeleteObject(self._hbmp)
            self._hbmp = None
            self._old = None
            self._bits = 0
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = dw
        bmi.bmiHeader.biHeight = -dh  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        hbmp = g.CreateDIBSection(self._hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            return False
        self._old = g.SelectObject(self._hdc_mem, hbmp)
        self._hbmp = hbmp
        self._bits = int(bits.value)
        self._w = dw
        self._h = dh
        return True

    def grab_scaled(self, sx: int, sy: int, sw: int, sh: int, dw: int, dh: int, *, copy_img: bool = True) -> Image.Image | None:
        if dw < 2 or dh < 2 or sw < 2 or sh < 2:
            return None
        if not self._ensure_dib(dw, dh):
            return None
        g = ctypes.windll.gdi32
        ok = g.StretchBlt(self._hdc_mem, 0, 0, dw, dh, self._hdc_src, sx, sy, sw, sh, 0x00CC0020)
        if not ok:
            return None
        raw = ctypes.string_at(self._bits, dw * dh * 4)
        im = Image.frombuffer("RGB", (dw, dh), raw, "raw", "BGRX", 0, 1)
        return im.copy() if copy_img else im


def _get_tls_mss() -> Any:
    sct = getattr(_TLS, "mss_instance", None)
    if sct is None:
        import mss

        sct = mss.MSS()
        _TLS.mss_instance = sct
    return sct


def _get_tls_gdi() -> _FastGdiCapturer:
    cap = getattr(_TLS, "gdi_capturer", None)
    if cap is None:
        cap = _FastGdiCapturer()
        _TLS.gdi_capturer = cap
    return cap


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
    capture_ms: float = 0.0
    encode_ms: float = 0.0
    quality_tier: str = "native"


@dataclass(frozen=True)
class RawScreenCapture:
    ts: float
    image: Image.Image
    display_id: int
    screen_left: int
    screen_top: int
    screen_width: int
    screen_height: int
    target_hwnd: int | None
    cursor_x: int | None
    cursor_y: int | None
    capture_ms: float


def get_cursor_pos() -> tuple[int, int] | None:
    """Return physical desktop (x, y) of the current Windows mouse cursor."""
    if sys.platform != "win32":
        return None
    ensure_dpi_aware()
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def _hwnd_uipi_blocked(hwnd: int) -> tuple[bool, str]:
    if sys.platform != "win32" or not hwnd:
        return False, ""
    try:
        if bool(ctypes.windll.shell32.IsUserAnAdmin()):
            return False, ""
        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        a = ctypes.windll.advapi32
        root = u.GetAncestor(wintypes.HWND(hwnd), 2) or hwnd  # GA_ROOT
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(wintypes.HWND(root), ctypes.byref(pid))
        if not pid.value or pid.value == os.getpid():
            return False, ""
        length = u.GetWindowTextLengthW(wintypes.HWND(root))
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(min(length + 1, 128))
            u.GetWindowTextW(wintypes.HWND(root), buf, len(buf))
            title = buf.value.strip()
        hproc = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not hproc:
            return True, title or "管理员窗口"
        try:
            htok = wintypes.HANDLE()
            if not a.OpenProcessToken(hproc, 0x0008, ctypes.byref(htok)):  # TOKEN_QUERY
                return True, title or "管理员窗口"
            try:
                elev = wintypes.DWORD(0)
                ret = wintypes.DWORD(0)
                if a.GetTokenInformation(htok, 20, ctypes.byref(elev), 4, ctypes.byref(ret)):  # TokenElevation
                    return bool(elev.value), title or "管理员窗口"
            finally:
                k.CloseHandle(htok)
        finally:
            k.CloseHandle(hproc)
    except Exception:
        pass
    return False, ""


def foreground_uipi_blocked(point: tuple[float, float] | None = None) -> tuple[bool, str]:
    """Detect whether the target point window (or foreground window) is elevated above this process."""
    if sys.platform != "win32":
        return False, ""
    try:
        u = ctypes.windll.user32
        if point is not None:
            pt = wintypes.POINT(int(round(point[0])), int(round(point[1])))
            hwnd = int(u.WindowFromPoint(pt) or 0)
            if hwnd:
                return _hwnd_uipi_blocked(hwnd)
        return _hwnd_uipi_blocked(int(u.GetForegroundWindow() or 0))
    except Exception:
        return False, ""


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


def capture_raw_screen(
    *,
    display_index: int = 1,
    target_hwnd: int | None = None,
    draw_cursor: bool = True,
) -> RawScreenCapture | None:
    """Grab primary monitor or a specific top-level window ONCE so multiple quality tiers share capture."""
    ensure_dpi_aware()
    t0 = time.perf_counter()
    ts = time.monotonic()
    left, top, sw, sh = 0, 0, 1920, 1080
    used_hwnd: int | None = None
    img: Image.Image | None = None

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
        sct = _get_tls_mss()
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
        img = Image.frombuffer("RGB", raw.size, raw.bgra, "raw", "BGRX", 0, 1).copy()
    except Exception:
        _TLS.mss_instance = None
        if target_hwnd is not None:
            return None
        from PIL import ImageGrab

        img = ImageGrab.grab().convert("RGB")
        sw, sh = img.size

    cursor = get_cursor_pos() if draw_cursor else None
    capture_ms = (time.perf_counter() - t0) * 1000.0
    return RawScreenCapture(
        ts=ts,
        image=img,
        display_id=display_index,
        screen_left=left,
        screen_top=top,
        screen_width=sw,
        screen_height=sh,
        target_hwnd=used_hwnd,
        cursor_x=cursor[0] if cursor else None,
        cursor_y=cursor[1] if cursor else None,
        capture_ms=capture_ms,
    )


def encode_frame_jpeg(
    raw: RawScreenCapture,
    seq: int,
    *,
    max_edge: int = 3840,
    jpeg_quality: int = 94,
    subsampling: int = 0,
    draw_cursor: bool = True,
    fast_scale: bool = False,
    quality_tier: str = "native",
) -> CapturedFrame:
    """Resize and JPEG-encode a `RawScreenCapture` for a specific quality tier."""
    t_enc = time.perf_counter()
    img = raw.image
    w, h = img.size
    if max(w, h) > max_edge > 0:
        scale = max_edge / float(max(w, h))
        nw = max(2, int(round(w * scale)))
        nh = max(2, int(round(h * scale)))
        resample = Image.Resampling.BOX if fast_scale else Image.Resampling.BILINEAR
        img = img.resize((nw, nh), resample)
        w, h = nw, nh
    elif draw_cursor and raw.cursor_x is not None and raw.cursor_y is not None:
        img = img.copy()

    if draw_cursor and raw.cursor_x is not None and raw.cursor_y is not None:
        _draw_cursor_on_image(img, raw.cursor_x, raw.cursor_y, raw.screen_left, raw.screen_top, raw.screen_width, raw.screen_height)

    buf = io.BytesIO()
    img.save(
        buf,
        format="JPEG",
        quality=max(20, min(95, jpeg_quality)),
        subsampling=subsampling,
        optimize=False,
    )
    encode_ms = (time.perf_counter() - t_enc) * 1000.0
    return CapturedFrame(
        seq=seq,
        ts=raw.ts,
        jpeg=buf.getvalue(),
        width=w,
        height=h,
        display_id=raw.display_id,
        screen_left=raw.screen_left,
        screen_top=raw.screen_top,
        screen_width=raw.screen_width,
        screen_height=raw.screen_height,
        target_hwnd=raw.target_hwnd,
        cursor_x=raw.cursor_x,
        cursor_y=raw.cursor_y,
        capture_ms=raw.capture_ms,
        encode_ms=encode_ms,
        quality_tier=quality_tier,
    )


def reencode_jpeg_bytes(
    jpeg_bytes: bytes,
    *,
    max_edge: int,
    jpeg_quality: int,
    subsampling: int = 2,
) -> tuple[bytes, int, int, float]:
    """Re-encode JPEG bytes when a custom/mock capture_fn supplies only JPEG (no RawScreenCapture)."""
    t0 = time.perf_counter()
    im = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
    w, h = im.size
    if max(w, h) > max_edge > 0:
        scale = max_edge / float(max(w, h))
        nw = max(2, int(round(w * scale)))
        nh = max(2, int(round(h * scale)))
        im = im.resize((nw, nh), Image.Resampling.BOX)
        w, h = nw, nh
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=max(20, min(95, jpeg_quality)), subsampling=subsampling, optimize=False)
    return buf.getvalue(), w, h, (time.perf_counter() - t0) * 1000.0


def capture_scaled_screen_jpeg(
    seq: int,
    *,
    max_edge: int = 960,
    jpeg_quality: int = 54,
    subsampling: int = 2,
    display_index: int = 1,
    target_hwnd: int | None = None,
    draw_cursor: bool = True,
    quality_tier: str = "turbo",
) -> CapturedFrame | None:
    """Fast single-pass Win32 GDI StretchBlt capture + JPEG encode (~30-35ms total vs ~95ms full mss+PIL)."""
    if sys.platform != "win32":
        return capture_screen_jpeg(
            seq,
            max_edge=max_edge,
            jpeg_quality=jpeg_quality,
            subsampling=subsampling,
            display_index=display_index,
            target_hwnd=target_hwnd,
            draw_cursor=draw_cursor,
            fast_scale=True,
            quality_tier=quality_tier,
        )
    ensure_dpi_aware()
    t0 = time.perf_counter()
    ts = time.monotonic()

    used_hwnd: int | None = None
    if target_hwnd is not None:
        u32 = ctypes.windll.user32
        if (
            not u32.IsWindow(wintypes.HWND(target_hwnd))
            or not u32.IsWindowVisible(wintypes.HWND(target_hwnd))
            or u32.IsIconic(wintypes.HWND(target_hwnd))
        ):
            return None
        rect = _get_window_rect(target_hwnd)
        if not rect:
            return None
        left, top, sw, sh = rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]
        if sw < 120 or sh < 80:
            return None
        used_hwnd = target_hwnd
    else:
        try:
            sct = _get_tls_mss()
            idx = display_index if display_index < len(sct.monitors) else 0
            mon = sct.monitors[idx]
            left, top, sw, sh = int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"])
        except Exception:
            u32 = ctypes.windll.user32
            left, top, sw, sh = 0, 0, int(u32.GetSystemMetrics(0)), int(u32.GetSystemMetrics(1))

    if max(sw, sh) > max_edge > 0:
        scale = max_edge / float(max(sw, sh))
        dw = max(2, int(round(sw * scale)))
        dh = max(2, int(round(sh * scale)))
    else:
        dw, dh = sw, sh

    gdi = _get_tls_gdi()
    img = gdi.grab_scaled(left, top, sw, sh, dw, dh, copy_img=draw_cursor)
    if img is None:
        return capture_screen_jpeg(
            seq,
            max_edge=max_edge,
            jpeg_quality=jpeg_quality,
            subsampling=subsampling,
            display_index=display_index,
            target_hwnd=target_hwnd,
            draw_cursor=draw_cursor,
            fast_scale=True,
            quality_tier=quality_tier,
        )

    cursor = get_cursor_pos() if draw_cursor else None
    capture_ms = (time.perf_counter() - t0) * 1000.0

    t_enc = time.perf_counter()
    if draw_cursor and cursor is not None:
        _draw_cursor_on_image(img, cursor[0], cursor[1], left, top, sw, sh)
    buf = io.BytesIO()
    img.save(
        buf,
        format="JPEG",
        quality=max(20, min(95, jpeg_quality)),
        subsampling=subsampling,
        optimize=False,
    )
    encode_ms = (time.perf_counter() - t_enc) * 1000.0
    return CapturedFrame(
        seq=seq,
        ts=ts,
        jpeg=buf.getvalue(),
        width=dw,
        height=dh,
        display_id=display_index,
        screen_left=left,
        screen_top=top,
        screen_width=sw,
        screen_height=sh,
        target_hwnd=used_hwnd,
        cursor_x=cursor[0] if cursor else None,
        cursor_y=cursor[1] if cursor else None,
        capture_ms=capture_ms,
        encode_ms=encode_ms,
        quality_tier=quality_tier,
    )


def capture_screen_jpeg(
    seq: int,
    *,
    max_edge: int = 3840,
    jpeg_quality: int = 94,
    subsampling: int = 0,
    display_index: int = 1,
    target_hwnd: int | None = None,
    draw_cursor: bool = True,
    fast_scale: bool = False,
    quality_tier: str = "native",
) -> CapturedFrame | None:
    """Capture primary monitor or a specific top-level window region with live virtual cursor."""
    raw = capture_raw_screen(display_index=display_index, target_hwnd=target_hwnd, draw_cursor=draw_cursor)
    if raw is None:
        return None
    return encode_frame_jpeg(
        raw,
        seq,
        max_edge=max_edge,
        jpeg_quality=jpeg_quality,
        subsampling=subsampling,
        draw_cursor=draw_cursor,
        fast_scale=fast_scale,
        quality_tier=quality_tier,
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
