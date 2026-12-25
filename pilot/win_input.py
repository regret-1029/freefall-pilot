"""Backward-compatible facade for Windows screen capture, SendInput injection, and wire execution.

Implementation lives in focused submodules:
- `pilot.win32_screen`    : DPI-aware screen/window capture, enumeration, focus, CF_HDROP clipboard
- `pilot.wire_commands`   : Freefall `computer.commands` wire parser
- `pilot.win32_injector`  : Low-level Win32 SendInput structs, `KillSwitch`, `WinInputInjector`
- `pilot.command_executor`: Generation-fenced `CommandExecutor`
"""

from __future__ import annotations

import asyncio  # re-exported for test patching (`pilot.win_input.asyncio.sleep`)

from .command_executor import MAX_TYPE_CHARS, TYPE_GAP_S, CommandExecutor
from .win32_injector import (
    EXTENDED_VKS,
    HARDWAREINPUT,
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYBDINPUT,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_SCANCODE,
    KEYEVENTF_UNICODE,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    MOUSEINPUT,
    OUR_TAG,
    SM_CXVIRTUALSCREEN,
    SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN,
    ULONG_PTR,
    VK_MAP,
    WHEEL_DELTA,
    HeldInputState,
    KillSwitch,
    WinInputInjector,
    _INPUTUNION,
)
from .win32_screen import (
    CapturedFrame,
    RawScreenCapture,
    _draw_cursor_on_image,
    _get_window_rect,
    _is_window_cloaked,
    _window_process_name,
    capture_raw_screen,
    capture_scaled_screen_jpeg,
    capture_screen_jpeg,
    encode_frame_jpeg,
    ensure_dpi_aware,
    focus_window_by_hwnd,
    frame_px_to_screen,
    get_cursor_pos,
    reencode_jpeg_bytes,
    get_primary_display_geometry,
    list_visible_windows,
    normalize_virtual_screen,
    set_clipboard_files,
)
from .wire_commands import ParsedWireCommand, _unescape_quoted, parse_wire_command

__all__ = [
    "asyncio",
    "OUR_TAG",
    "VK_MAP",
    "EXTENDED_VKS",
    "TYPE_GAP_S",
    "MAX_TYPE_CHARS",
    "CapturedFrame",
    "ensure_dpi_aware",
    "get_cursor_pos",
    "list_visible_windows",
    "focus_window_by_hwnd",
    "set_clipboard_files",
    "get_primary_display_geometry",
    "capture_screen_jpeg",
    "normalize_virtual_screen",
    "frame_px_to_screen",
    "ParsedWireCommand",
    "parse_wire_command",
    "KillSwitch",
    "HeldInputState",
    "WinInputInjector",
    "CommandExecutor",
]
