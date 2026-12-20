"""DPI-aware Windows screen capture and Freefall canonical command executor (SendInput)."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import io
import logging
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PIL import Image

logger = logging.getLogger("pilot.win_input")

# Matches Freefall's OUR_TAG so Freefall's own interrupt hooks recognize injected events.
OUR_TAG = 0x4646414C

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

TYPE_GAP_S = 0.015
MAX_TYPE_CHARS = 1000

ULONG_PTR = ctypes.c_size_t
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


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


VK_MAP: dict[str, int] = {
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"},
    **{c: ord(c) for c in "0123456789"},
    "return": 0x0D,
    "enter": 0x0D,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "escape": 0x1B,
    "esc": 0x1B,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "page_up": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "page_down": 0x22,
    "pgdn": 0x22,
    "insert": 0x2D,
    "shift": 0xA0,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "ctrl": 0xA2,
    "control": 0xA2,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0xA4,
    "option": 0xA4,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "win": 0x5B,
    "cmd": 0x5B,
    "command": 0x5B,
    "super": 0x5B,
    "meta": 0x5B,
    "rwin": 0x5C,
    "capslock": 0x14,
    "minus": 0xBD,
    "equal": 0xBB,
    "comma": 0xBC,
    "period": 0xBE,
    "slash": 0xBF,
    "backslash": 0xDC,
    "semicolon": 0xBA,
    "quote": 0xDE,
    "grave": 0xC0,
    "lbracket": 0xDB,
    "rbracket": 0xDD,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5,
}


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
) -> CapturedFrame:
    """Capture primary monitor and encode to JPEG at bounded max_edge."""
    ensure_dpi_aware()
    ts = time.monotonic()
    left, top, sw, sh = 0, 0, 1920, 1080
    img: Image.Image

    try:
        import mss

        with mss.MSS() as sct:
            idx = display_index if display_index < len(sct.monitors) else 0
            mon = sct.monitors[idx]
            left, top, sw, sh = int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"])
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception:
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


def _unescape_quoted(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    out: list[str] = []
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == "t":
                out.append("\t")
            elif nxt == "r":
                out.append("\r")
            elif nxt in ('"', "\\"):
                out.append(nxt)
            else:
                out.append("\\" + nxt)
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


@dataclass
class ParsedWireCommand:
    verb: str
    args: dict[str, Any]
    raw: str


_QUOTED_CMD = re.compile(r'^(type|open|say|done|note)\s+(".*")$', re.S)


def parse_wire_command(line: str) -> ParsedWireCommand:
    """Parse canonical Freefall computer.commands line."""
    raw = line.strip()
    if not raw:
        raise ValueError("empty command")
    m = _QUOTED_CMD.match(raw)
    if m:
        return ParsedWireCommand(m.group(1), {"text": _unescape_quoted(m.group(2))}, raw)

    parts = raw.split()
    verb = parts[0].lower()
    rest = parts[1:]

    if verb in ("move", "double"):
        if len(rest) < 2:
            raise ValueError(f"{verb} needs x y")
        return ParsedWireCommand(verb, {"x": int(float(rest[0])), "y": int(float(rest[1]))}, raw)
    if verb == "click":
        if len(rest) < 2:
            raise ValueError("click needs x y")
        x, y = int(float(rest[0])), int(float(rest[1]))
        button = "left"
        count = 1
        for tok in rest[2:]:
            tl = tok.lower()
            if tl in ("left", "right", "middle"):
                button = tl
            elif tl.startswith("x") and tl[1:].isdigit():
                count = max(1, min(3, int(tl[1:])))
        return ParsedWireCommand("click", {"x": x, "y": y, "button": button, "count": count}, raw)
    if verb == "drag":
        if len(rest) < 4:
            raise ValueError("drag needs x1 y1 x2 y2")
        return ParsedWireCommand(
            "drag",
            {
                "x1": int(float(rest[0])),
                "y1": int(float(rest[1])),
                "x2": int(float(rest[2])),
                "y2": int(float(rest[3])),
            },
            raw,
        )
    if verb == "scroll":
        if len(rest) < 4:
            raise ValueError("scroll needs x y dx dy")
        return ParsedWireCommand(
            "scroll",
            {
                "x": int(float(rest[0])),
                "y": int(float(rest[1])),
                "dx": int(float(rest[2])),
                "dy": int(float(rest[3])),
            },
            raw,
        )
    if verb == "press":
        if not rest:
            raise ValueError("press needs key combo")
        keys = [k.strip().lower() for k in rest[0].split("+") if k.strip()]
        return ParsedWireCommand("press", {"keys": keys}, raw)
    if verb in ("hold", "release"):
        if not rest:
            raise ValueError(f"{verb} needs target")
        return ParsedWireCommand(verb, {"key": rest[0].lower()}, raw)
    if verb == "wait":
        ms = int(float(rest[0])) if rest else 250
        return ParsedWireCommand("wait", {"ms": max(0, min(10_000, ms))}, raw)
    if verb in ("copy", "inspect", "highlight", "point", "circle", "arrow", "ink", "task", "say", "done", "note"):
        return ParsedWireCommand(verb, {"rest": rest}, raw)
    if verb in ("type", "open"):
        # Unquoted fallback
        text = raw[len(verb):].strip()
        return ParsedWireCommand(verb, {"text": _unescape_quoted(text)}, raw)
    raise ValueError(f"unsupported verb: {verb}")


class KillSwitch:
    """Thread-safe emergency stop flag for input execution."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def trip(self) -> None:
        self._event.set()

    def reset(self) -> None:
        self._event.clear()

    @property
    def stopped(self) -> bool:
        return self._event.is_set()


@dataclass
class HeldInputState:
    keys: list[str] = field(default_factory=list)
    mouse_button: str | None = None
    mouse_down_pos: tuple[float, float] | None = None


class WinInputInjector:
    """Low-level Windows SendInput wrapper with OUR_TAG and safe key/mouse release."""

    def __init__(self) -> None:
        ensure_dpi_aware()
        self.held = HeldInputState()
        self._lock = threading.Lock()

    def _virtual_screen(self) -> tuple[int, int, int, int]:
        if sys.platform != "win32":
            return 0, 0, 1920, 1080
        u = ctypes.windll.user32
        return (
            int(u.GetSystemMetrics(SM_XVIRTUALSCREEN)),
            int(u.GetSystemMetrics(SM_YVIRTUALSCREEN)),
            int(u.GetSystemMetrics(SM_CXVIRTUALSCREEN)),
            int(u.GetSystemMetrics(SM_CYVIRTUALSCREEN)),
        )

    def _send(self, items: list[INPUT]) -> None:
        if sys.platform != "win32" or not items:
            return
        arr = (INPUT * len(items))(*items)
        ctypes.windll.user32.SendInput(len(items), ctypes.byref(arr), ctypes.sizeof(INPUT))

    def _mouse(self, flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
        inp = INPUT()
        inp.type = INPUT_MOUSE
        inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OUR_TAG)
        return inp

    def _key(self, vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.ki = KEYBDINPUT(vk, scan, flags, 0, OUR_TAG)
        return inp

    def move(self, x: float, y: float) -> None:
        vl, vt, vw, vh = self._virtual_screen()
        nx, ny = normalize_virtual_screen(x, y, vl, vt, vw, vh)
        with self._lock:
            self._send([self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)])

    def mouse_down(self, x: float, y: float, button: str = "left") -> None:
        self.move(x, y)
        flag = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}[button]
        with self._lock:
            self._send([self._mouse(flag)])
            self.held.mouse_button = button
            self.held.mouse_down_pos = (x, y)

    def mouse_up(self, x: float, y: float, button: str = "left") -> None:
        self.move(x, y)
        flag = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}[button]
        with self._lock:
            self._send([self._mouse(flag)])
            if self.held.mouse_button == button:
                self.held.mouse_button = None
                self.held.mouse_down_pos = None

    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        down = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}[button]
        up = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}[button]
        self.move(x, y)
        time.sleep(0.015)
        for i in range(max(1, count)):
            with self._lock:
                self._send([self._mouse(down), self._mouse(up)])
            if i + 1 < count:
                time.sleep(0.06)

    def scroll(self, x: float, y: float, dx: int, dy: int) -> None:
        self.move(x, y)
        events: list[INPUT] = []
        if dy:
            events.append(self._mouse(MOUSEEVENTF_WHEEL, data=int(dy * WHEEL_DELTA)))
        if dx:
            events.append(self._mouse(MOUSEEVENTF_HWHEEL, data=int(dx * WHEEL_DELTA)))
        with self._lock:
            self._send(events)

    def key_down(self, key_name: str) -> None:
        vk = VK_MAP.get(key_name.lower())
        if vk is None:
            raise ValueError(f"unknown key: {key_name}")
        flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        with self._lock:
            self._send([self._key(vk=vk, flags=flags)])
            if key_name.lower() not in self.held.keys:
                self.held.keys.append(key_name.lower())

    def key_up(self, key_name: str) -> None:
        vk = VK_MAP.get(key_name.lower())
        if vk is None:
            return
        flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
        with self._lock:
            self._send([self._key(vk=vk, flags=flags)])
            if key_name.lower() in self.held.keys:
                self.held.keys.remove(key_name.lower())

    def press_combo(self, keys: list[str]) -> None:
        for k in keys:
            self.key_down(k)
        time.sleep(0.02)
        for k in reversed(keys):
            self.key_up(k)

    def type_unicode_char(self, ch: str) -> None:
        if ch == "\n":
            self.press_combo(["return"])
            return
        if ch == "\t":
            self.press_combo(["tab"])
            return
        # Handle UTF-16 surrogate pairs cleanly for emoji / CJK Extension B
        encoded = ch.encode("utf-16-le")
        units = [int.from_bytes(encoded[i : i + 2], "little") for i in range(0, len(encoded), 2)]
        events: list[INPUT] = []
        for u in units:
            events.append(self._key(vk=0, scan=u, flags=KEYEVENTF_UNICODE))
            events.append(self._key(vk=0, scan=u, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        with self._lock:
            self._send(events)

    def release_all(self) -> list[str]:
        """Release every held key and mouse button immediately."""
        released: list[str] = []
        with self._lock:
            btn = self.held.mouse_button
            pos = self.held.mouse_down_pos
            keys = list(reversed(self.held.keys))
            self.held.mouse_button = None
            self.held.mouse_down_pos = None
            self.held.keys.clear()
        if btn:
            if pos:
                self.move(pos[0], pos[1])
            flag = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}[btn]
            with self._lock:
                self._send([self._mouse(flag)])
            released.append(f"mouse_{btn}")
        for k in keys:
            vk = VK_MAP.get(k)
            if vk is not None:
                flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
                with self._lock:
                    self._send([self._key(vk=vk, flags=flags)])
                released.append(k)
        return released


class CommandExecutor:
    """Executes Freefall wire commands in dry-run (log-only) or live (drive) mode."""

    def __init__(
        self,
        *,
        injector: WinInputInjector | None = None,
        killswitch: KillSwitch | None = None,
        open_app_callback: Callable[[str], tuple[bool, str]] | None = None,
    ) -> None:
        self.injector = injector or WinInputInjector()
        self.killswitch = killswitch or KillSwitch()
        self.open_app_callback = open_app_callback

    def release_all(self) -> list[str]:
        return self.injector.release_all()

    async def execute_wire_item(
        self,
        item: dict[str, Any],
        frame: CapturedFrame | None,
        *,
        live: bool,
    ) -> dict[str, Any]:
        """Execute a single `computer.commands` item and return a `computer.command.results` dict."""
        cmd_id = str(item.get("cmd_id") or "")
        line = str(item.get("line") or "")
        at = time.monotonic()

        if self.killswitch.stopped:
            return {"cmd_id": cmd_id, "ok": False, "error": "stopped by emergency stop", "at": at}

        try:
            parsed = parse_wire_command(line)
        except Exception as exc:
            return {"cmd_id": cmd_id, "ok": False, "error": f"parse_error: {exc}", "at": at}

        # Non-mutating verbs succeed in every mode without injecting OS events.
        if parsed.verb in ("say", "done", "note", "task", "inspect", "highlight", "point", "circle", "arrow", "ink"):
            return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}

        if parsed.verb == "wait":
            ms = int(parsed.args.get("ms", 250))
            end = time.monotonic() + (ms / 1000.0)
            while time.monotonic() < end:
                if self.killswitch.stopped:
                    return {"cmd_id": cmd_id, "ok": False, "error": "stopped during wait", "at": time.monotonic()}
                await asyncio.sleep(min(0.05, max(0.0, end - time.monotonic())))
            return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}

        # Dry-run or guide mode NEVER touches OS input or launches apps.
        if not live:
            logger.info("[dry-run] planned command: %s", line)
            return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}

        # Live execution (drive mode only!)
        try:
            if parsed.verb == "open":
                app_name = str(parsed.args.get("text", "")).strip()
                ok, detail = await asyncio.to_thread(self._open_app, app_name)
                if not ok:
                    return {"cmd_id": cmd_id, "ok": False, "error": f"open_not_found: {detail}", "at": time.monotonic()}
                return {
                    "cmd_id": cmd_id,
                    "ok": True,
                    "at": time.monotonic(),
                    "observed": {"opened_app": detail[:256]},
                }

            if parsed.verb == "copy":
                # Acknowledge copy without crashing; image bytes are in item.get("image")
                return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}

            if parsed.verb in ("move", "click", "double", "drag", "scroll") and frame is None:
                return {"cmd_id": cmd_id, "ok": False, "error": "no frame geometry for coordinate mapping", "at": at}

            if parsed.verb == "move":
                gx, gy = frame_px_to_screen(parsed.args["x"], parsed.args["y"], frame)  # type: ignore[arg-type]
                await asyncio.to_thread(self.injector.move, gx, gy)
            elif parsed.verb == "click":
                gx, gy = frame_px_to_screen(parsed.args["x"], parsed.args["y"], frame)  # type: ignore[arg-type]
                await asyncio.to_thread(
                    self.injector.click, gx, gy, parsed.args["button"], parsed.args["count"]
                )
            elif parsed.verb == "double":
                gx, gy = frame_px_to_screen(parsed.args["x"], parsed.args["y"], frame)  # type: ignore[arg-type]
                await asyncio.to_thread(self.injector.click, gx, gy, "left", 2)
            elif parsed.verb == "drag":
                x1, y1 = frame_px_to_screen(parsed.args["x1"], parsed.args["y1"], frame)  # type: ignore[arg-type]
                x2, y2 = frame_px_to_screen(parsed.args["x2"], parsed.args["y2"], frame)  # type: ignore[arg-type]
                await self._do_drag(x1, y1, x2, y2)
            elif parsed.verb == "scroll":
                gx, gy = frame_px_to_screen(parsed.args["x"], parsed.args["y"], frame)  # type: ignore[arg-type]
                await asyncio.to_thread(self.injector.scroll, gx, gy, parsed.args["dx"], parsed.args["dy"])
            elif parsed.verb == "type":
                text = str(parsed.args.get("text", ""))
                if len(text) > MAX_TYPE_CHARS:
                    return {
                        "cmd_id": cmd_id,
                        "ok": False,
                        "error": f"type of {len(text)} characters exceeds limit {MAX_TYPE_CHARS}",
                        "at": time.monotonic(),
                    }
                for ch in text:
                    if self.killswitch.stopped:
                        self.injector.release_all()
                        return {"cmd_id": cmd_id, "ok": False, "error": "stopped during type", "at": time.monotonic()}
                    await asyncio.to_thread(self.injector.type_unicode_char, ch)
                    await asyncio.sleep(TYPE_GAP_S)
            elif parsed.verb == "press":
                await asyncio.to_thread(self.injector.press_combo, parsed.args["keys"])
            elif parsed.verb == "hold":
                k = parsed.args["key"]
                if k == "mouse":
                    pos = self.injector.held.mouse_down_pos or (0.0, 0.0)
                    await asyncio.to_thread(self.injector.mouse_down, pos[0], pos[1], "left")
                else:
                    await asyncio.to_thread(self.injector.key_down, k)
            elif parsed.verb == "release":
                k = parsed.args["key"]
                if k == "all":
                    await asyncio.to_thread(self.injector.release_all)
                elif k == "mouse":
                    pos = self.injector.held.mouse_down_pos or (0.0, 0.0)
                    await asyncio.to_thread(self.injector.mouse_up, pos[0], pos[1], "left")
                else:
                    await asyncio.to_thread(self.injector.key_up, k)
            else:
                return {"cmd_id": cmd_id, "ok": False, "error": f"unhandled verb: {parsed.verb}", "at": time.monotonic()}

            return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}
        except Exception as exc:
            self.injector.release_all()
            return {"cmd_id": cmd_id, "ok": False, "error": str(exc), "at": time.monotonic()}

    async def _do_drag(self, x1: float, y1: float, x2: float, y2: float, steps: int = 12) -> None:
        await asyncio.to_thread(self.injector.mouse_down, x1, y1, "left")
        try:
            for i in range(1, steps + 1):
                if self.killswitch.stopped:
                    raise RuntimeError("stopped during drag")
                t = i / steps
                await asyncio.to_thread(self.injector.move, x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)
                await asyncio.sleep(0.015)
        finally:
            await asyncio.to_thread(self.injector.mouse_up, x2, y2, "left")

    def _open_app(self, app_name: str) -> tuple[bool, str]:
        if not app_name:
            return False, "empty app name"
        if self.open_app_callback:
            ok, msg = self.open_app_callback(app_name)
            if ok:
                return True, msg
        if sys.platform != "win32":
            return False, "non-windows"
        # Safe fallback for common Windows built-in apps or existing paths
        well_known = {
            "notepad": "notepad.exe",
            "记事本": "notepad.exe",
            "calculator": "calc.exe",
            "计算器": "calc.exe",
            "explorer": "explorer.exe",
            "文件资源管理器": "explorer.exe",
            "paint": "mspaint.exe",
            "画图": "mspaint.exe",
            "cmd": "cmd.exe",
            "powershell": "powershell.exe",
            "edge": "msedge.exe",
            "chrome": "chrome.exe",
        }
        target = well_known.get(app_name.lower())
        if target:
            subprocess.Popen([target], close_fds=True)
            return True, app_name
        p = Path(app_name)
        if p.exists():
            os.startfile(str(p))  # type: ignore[attr-defined]
            return True, p.name
        return False, f"app '{app_name}' not found"
