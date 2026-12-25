"""Low-level Windows SendInput ctypes bindings, KillSwitch, and WinInputInjector."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Callable

from .win32_screen import ensure_dpi_aware, get_cursor_pos, normalize_virtual_screen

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
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0

_SCAN_CACHE: dict[int, int] = {}


def _vk_to_scancode(vk: int) -> int:
    """Translate Win32 virtual key to hardware DirectInput scan code (cached)."""
    if sys.platform != "win32" or not vk:
        return 0
    hit = _SCAN_CACHE.get(vk)
    if hit is not None:
        return hit
    try:
        sc = int(ctypes.windll.user32.MapVirtualKeyW(int(vk), MAPVK_VK_TO_VSC) or 0) & 0xFFFF
    except Exception:
        sc = 0
    _SCAN_CACHE[vk] = sc
    return sc

WHEEL_DELTA = 120
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

ULONG_PTR = ctypes.c_size_t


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
    "tilde": 0xC0,
    "backtick": 0xC0,
    "lbracket": 0xDB,
    "rbracket": 0xDD,
    "printscreen": 0x2C,
    "pause": 0x13,
    "apps": 0x5D,
    "menu": 0x5D,
    **{f"num{i}": 0x60 + i for i in range(10)},
    "volume_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_stop": 0xB2,
    "media_play_pause": 0xB3,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5,
}


class KillSwitch:
    """Thread-safe emergency stop flag with monotonic operation generation.

    Every `trip()` AND every `reset()` advances `generation` so an older in-flight
    command holding a pre-stop generation can NEVER resume after control is unlocked.
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.RLock()
        self._generation: int = 1

    def trip(self) -> int:
        with self._lock:
            self._event.set()
            self._generation += 1
            return self._generation

    def reset(self) -> int:
        with self._lock:
            self._event.clear()
            self._generation += 1
            return self._generation

    @property
    def stopped(self) -> bool:
        with self._lock:
            return self._event.is_set()

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def snapshot(self) -> int | None:
        with self._lock:
            if self._event.is_set():
                return None
            return self._generation

    def is_valid(self, gen: int) -> bool:
        with self._lock:
            return (not self._event.is_set()) and self._generation == gen

    def run_if_valid(self, gen: int, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[bool, Any]:
        with self._lock:
            if self._event.is_set() or self._generation != gen:
                return False, None
            return True, fn(*args, **kwargs)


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

    def move_rel(self, dx: int, dy: int) -> None:
        """Pixel-exact relative mouse movement (bypasses Windows Enhance Pointer Precision drift)."""
        if dx == 0 and dy == 0:
            return
        pos = get_cursor_pos()
        if pos is not None:
            vl, vt, vw, vh = self._virtual_screen()
            tx = max(vl, min(vl + max(1, vw) - 1, pos[0] + int(dx)))
            ty = max(vt, min(vt + max(1, vh) - 1, pos[1] + int(dy)))
            nx, ny = normalize_virtual_screen(tx, ty, vl, vt, vw, vh)
            with self._lock:
                self._send([self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)])
            return
        with self._lock:
            self._send([self._mouse(MOUSEEVENTF_MOVE, int(dx), int(dy))])

    def move_rel_raw(
        self,
        dx: int,
        dy: int,
        *,
        steps: int = 1,
        duration_s: float = 0.0,
        stop_gate: Any = None,
        generation: int | None = None,
    ) -> None:
        """Genuine raw relative MOUSEEVENTF_MOVE delta (NO ABSOLUTE flag) for 3D/FPS game camera turning."""
        tdx, tdy = int(dx), int(dy)
        if tdx == 0 and tdy == 0:
            return
        n = max(1, int(steps))
        if duration_s > 0.015 and n == 1:
            n = max(2, min(60, int(round(duration_s * 90))))
        if n <= 1:
            with self._lock:
                self._send([self._mouse(MOUSEEVENTF_MOVE, tdx, tdy)])
            return
        step_sleep = max(0.004, duration_s / float(n)) if duration_s > 0 else 0.008
        sent_x = 0
        sent_y = 0
        for i in range(1, n + 1):
            if stop_gate is not None and generation is not None and not stop_gate.is_valid(generation):
                break
            target_x = int(round(tdx * i / n))
            target_y = int(round(tdy * i / n))
            sx = target_x - sent_x
            sy = target_y - sent_y
            sent_x = target_x
            sent_y = target_y
            if sx or sy:
                with self._lock:
                    self._send([self._mouse(MOUSEEVENTF_MOVE, sx, sy)])
            if i < n:
                time.sleep(step_sleep)

    def mouse_hold(
        self,
        button: str = "left",
        duration_s: float = 0.5,
        *,
        x: float | None = None,
        y: float | None = None,
        stop_gate: Any = None,
        generation: int | None = None,
    ) -> None:
        """Hold a mouse button for `duration_s` (mining/shooting/charging/aiming), releasing safely on E-Stop."""
        btn = button if button in ("left", "right", "middle") else "left"
        dur = max(0.03, min(15.0, float(duration_s)))
        if x is not None and y is not None:
            self.mouse_down(x, y, btn)
        else:
            self.mouse_down_here(btn)
        try:
            deadline = time.monotonic() + dur
            while time.monotonic() < deadline:
                if stop_gate is not None and generation is not None and not stop_gate.is_valid(generation):
                    break
                time.sleep(min(0.02, max(0.002, deadline - time.monotonic())))
        finally:
            self.mouse_up_here(btn)

    def mouse_drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        button: str = "left",
        duration_s: float = 0.25,
        stop_gate: Any = None,
        generation: int | None = None,
    ) -> None:
        """Smoothly drag from (x1, y1) to (x2, y2) in physical screen pixels."""
        btn = button if button in ("left", "right", "middle") else "left"
        steps = max(4, min(40, int(round(max(0.08, float(duration_s)) * 60))))
        step_sleep = max(0.006, float(duration_s) / float(steps))
        self.mouse_down(x1, y1, btn)
        try:
            time.sleep(0.025)
            for i in range(1, steps + 1):
                if stop_gate is not None and generation is not None and not stop_gate.is_valid(generation):
                    break
                frac = i / float(steps)
                self.move(x1 + (x2 - x1) * frac, y1 + (y2 - y1) * frac)
                time.sleep(step_sleep)
            time.sleep(0.02)
        finally:
            self.mouse_up_here(btn)

    def click_here(self, button: str = "left", count: int = 1) -> None:
        down = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}[button]
        up = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}[button]
        for i in range(max(1, count)):
            with self._lock:
                self._send([self._mouse(down), self._mouse(up)])
            if i + 1 < count:
                time.sleep(0.06)

    def mouse_down_here(self, button: str = "left") -> None:
        flag = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}[button]
        with self._lock:
            self._send([self._mouse(flag)])
            self.held.mouse_button = button

    def mouse_up_here(self, button: str = "left") -> None:
        flag = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}[button]
        with self._lock:
            self._send([self._mouse(flag)])
            if self.held.mouse_button == button:
                self.held.mouse_button = None

    def scroll_here(self, dx: int, dy: int) -> None:
        events: list[INPUT] = []
        if dy:
            events.append(self._mouse(MOUSEEVENTF_WHEEL, data=int(dy * WHEEL_DELTA)))
        if dx:
            events.append(self._mouse(MOUSEEVENTF_HWHEEL, data=int(dx * WHEEL_DELTA)))
        if events:
            with self._lock:
                self._send(events)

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

    def key_down(self, key_name: str, *, game_scancode: bool = False) -> None:
        k = key_name.lower()
        vk = VK_MAP.get(k)
        if vk is None:
            raise ValueError(f"unknown key: {key_name}")
        scan = _vk_to_scancode(vk)
        flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        if game_scancode and scan:
            ev = self._key(vk=0, scan=scan, flags=flags | KEYEVENTF_SCANCODE)
        else:
            # Always include hardware scan code alongside wVk so BOTH desktop apps & DirectInput games work!
            ev = self._key(vk=vk, scan=scan, flags=flags)
        with self._lock:
            self._send([ev])
            if k not in self.held.keys:
                self.held.keys.append(k)

    def key_up(self, key_name: str, *, game_scancode: bool = False) -> None:
        k = key_name.lower()
        vk = VK_MAP.get(k)
        if vk is None:
            return
        scan = _vk_to_scancode(vk)
        flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
        if game_scancode and scan:
            ev = self._key(vk=0, scan=scan, flags=flags | KEYEVENTF_SCANCODE)
        else:
            ev = self._key(vk=vk, scan=scan, flags=flags)
        with self._lock:
            self._send([ev])
            if k in self.held.keys:
                self.held.keys.remove(k)

    def press_combo(self, keys: list[str], *, hold_ms: int = 35, game_scancode: bool = False) -> None:
        for k in keys:
            self.key_down(k, game_scancode=game_scancode)
        time.sleep(max(0.015, min(0.5, hold_ms / 1000.0)))
        for k in reversed(keys):
            self.key_up(k, game_scancode=game_scancode)

    def key_tap(
        self,
        key_name: str,
        *,
        count: int = 1,
        hold_ms: int = 60,
        interval_ms: int = 65,
        game_scancode: bool = True,
        stop_gate: Any = None,
        generation: int | None = None,
    ) -> None:
        """Game-reliable key tap (default 60ms hold + hardware scan code so 60fps engines never drop presses)."""
        n = max(1, min(30, int(count)))
        hold_s = max(0.025, min(0.5, hold_ms / 1000.0))
        gap_s = max(0.02, min(1.0, interval_ms / 1000.0))
        for i in range(n):
            if stop_gate is not None and generation is not None and not stop_gate.is_valid(generation):
                break
            self.key_down(key_name, game_scancode=game_scancode)
            try:
                time.sleep(hold_s)
            finally:
                self.key_up(key_name, game_scancode=game_scancode)
            if i + 1 < n:
                time.sleep(gap_s)

    def combo_hold(
        self,
        keys: list[str],
        duration_s: float = 1.0,
        *,
        game_scancode: bool = True,
        stop_gate: Any = None,
        generation: int | None = None,
    ) -> None:
        """Hold one or more keys (e.g. ['w'] or ['shift', 'w'] to sprint) for `duration_s`, StopGate-fenced."""
        clean = [str(k).strip().lower() for k in keys if str(k).strip()]
        if not clean:
            return
        dur = max(0.04, min(20.0, float(duration_s)))
        for k in clean:
            self.key_down(k, game_scancode=game_scancode)
        try:
            deadline = time.monotonic() + dur
            while time.monotonic() < deadline:
                if stop_gate is not None and generation is not None and not stop_gate.is_valid(generation):
                    break
                time.sleep(min(0.02, max(0.002, deadline - time.monotonic())))
        finally:
            for k in reversed(clean):
                self.key_up(k, game_scancode=game_scancode)

    def key_hold(
        self,
        key_name: str,
        duration_s: float = 1.0,
        *,
        game_scancode: bool = True,
        stop_gate: Any = None,
        generation: int | None = None,
    ) -> None:
        self.combo_hold([key_name], duration_s, game_scancode=game_scancode, stop_gate=stop_gate, generation=generation)

    def type_unicode_char(self, ch: str) -> None:
        if ch == "\n":
            self.press_combo(["return"])
            return
        if ch == "\t":
            self.press_combo(["tab"])
            return
        encoded = ch.encode("utf-16-le")
        units = [int.from_bytes(encoded[i : i + 2], "little") for i in range(0, len(encoded), 2)]
        events: list[INPUT] = []
        for u in units:
            events.append(self._key(vk=0, scan=u, flags=KEYEVENTF_UNICODE))
            events.append(self._key(vk=0, scan=u, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        with self._lock:
            self._send(events)

    def release_all(self) -> list[str]:
        """Release every held key and mouse button immediately IN PLACE (never moves cursor)."""
        released: list[str] = []
        with self._lock:
            btn = self.held.mouse_button
            keys = list(reversed(self.held.keys))
            self.held.mouse_button = None
            self.held.mouse_down_pos = None
            self.held.keys.clear()
        if btn:
            flag = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}[btn]
            with self._lock:
                self._send([self._mouse(flag)])
            released.append(f"mouse_{btn}")
        for k in keys:
            vk = VK_MAP.get(k)
            if vk is not None:
                scan = _vk_to_scancode(vk)
                flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
                evs = [self._key(vk=vk, scan=scan, flags=flags)]
                if scan:
                    evs.append(self._key(vk=0, scan=scan, flags=flags | KEYEVENTF_SCANCODE))
                with self._lock:
                    self._send(evs)
                released.append(k)
        return released
