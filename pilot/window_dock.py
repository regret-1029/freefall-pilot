"""Win32 AI Quick Dock & One-Click Side-by-Side Split-Screen Snapper.

Avoids brittle iframe embedding (blocked by X-Frame-Options/CSP on Doubao/DeepSeek/Gemini/ChatGPT)
by cleanly waking/focusing the user's real desktop AI windows and snapping them side-by-side
with the Freefall Pilot Desktop Workbench using native Win32 work-area geometry.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from ctypes import wintypes
from typing import Any

from .stop_gate import ControlLockedError, StopGate
from .wake import WakeManager, WakeAppSpec

logger = logging.getLogger("pilot.window_dock")

SPI_GETWORKAREA = 0x0030
SW_RESTORE = 9
HWND_TOP = 0
SWP_SHOWWINDOW = 0x0040
SWP_NOZORDER = 0x0004


def _get_work_area() -> tuple[int, int, int, int]:
    """Return usable primary monitor work area (left, top, right, bottom), excluding taskbar."""
    if sys.platform != "win32":
        return 0, 0, 1920, 1040
    rect = wintypes.RECT()
    ok = ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    if not ok or rect.right <= rect.left or rect.bottom <= rect.top:
        return 0, 0, 1920, 1040
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def _proc_name_for_hwnd(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not hproc:
        return ""
    try:
        size = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1].lower()
    finally:
        kernel32.CloseHandle(hproc)
    return ""


def _find_visible_window(
    *,
    title_keywords: tuple[str, ...] = (),
    process_names: tuple[str, ...] = (),
    exclude_title_substrings: tuple[str, ...] = ("Freefall Pilot Dynamic Island",),
) -> tuple[int, str]:
    if sys.platform != "win32":
        return 0, ""
    user32 = ctypes.windll.user32
    matches: list[tuple[int, int, str]] = []  # (priority, hwnd, title)
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if any(ex.lower() in title.lower() for ex in exclude_title_substrings):
            return True
        tl = title.lower()
        pname = _proc_name_for_hwnd(hwnd) if process_names else ""
        if pname and pname in process_names:
            matches.append((0, int(hwnd), title))
        elif title_keywords and any(kw in tl for kw in title_keywords):
            matches.append((1, int(hwnd), title))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    if not matches:
        return 0, ""
    matches.sort(key=lambda x: x[0])
    _, hwnd, title = matches[0]
    return hwnd, title


def _move_window(hwnd: int, x: int, y: int, w: int, h: int, *, foreground: bool = False) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    try:
        user32.ShowWindow(hwnd, SW_RESTORE)
        ok = bool(
            user32.SetWindowPos(
                hwnd,
                HWND_TOP,
                int(x),
                int(y),
                max(360, int(w)),
                max(320, int(h)),
                SWP_SHOWWINDOW,
            )
        )
        if foreground:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        return ok
    except Exception as exc:
        logger.debug("move_window failed for hwnd=%s: %s", hwnd, exc)
        return False


def dock_ai_window(
    app_id: str,
    *,
    action: str = "split",
    wake: WakeManager,
    stop_gate: StopGate | None = None,
    generation: int | None = None,
) -> dict[str, Any]:
    """Focus, launch, or side-by-side split-snap an AI desktop app alongside Freefall Pilot.

    actions:
      - `restore` : restore the Pilot desktop window to a centered comfortable size
      - `focus`   : wake / focus the target AI desktop app
      - `split`   : snap Pilot desktop window to the left half & target AI desktop app to the right half
    """
    act = (action or "split").strip().lower()
    if stop_gate is not None and generation is not None and not stop_gate.is_valid(generation):
        raise ControlLockedError("急停已拦截窗口操作")

    left, top, right, bottom = _get_work_area()
    work_w = max(800, right - left)
    work_h = max(600, bottom - top)

    pilot_hwnd, pilot_title = _find_visible_window(title_keywords=("掌舵 · freefall pilot",))

    if act == "restore":
        if not pilot_hwnd:
            return {"ok": False, "action": "restore", "message": "未找到掌舵桌面窗口"}
        w = min(1240, int(work_w * 0.78))
        h = min(820, int(work_h * 0.82))
        x = left + (work_w - w) // 2
        y = top + (work_h - h) // 2
        _move_window(pilot_hwnd, x, y, w, h, foreground=True)
        return {"ok": True, "action": "restore", "message": "已恢复掌舵居中窗口布局"}

    # Map agent IDs cleanly to wake app_ids
    aid = (app_id or "").strip().lower()
    if aid == "codex":
        aid = "chatgpt"
    spec: WakeAppSpec | None = wake.specs.get(aid)
    if spec is None:
        return {"ok": False, "action": act, "app_id": aid, "message": f"不支持停靠的桌面应用：{aid}"}

    # Wake / focus the target app first (honoring stop_gate)
    wake_res = wake.wake(aid, generation=generation)
    if wake_res.get("aborted"):
        raise ControlLockedError(str(wake_res.get("message") or "急停已拦截窗口切换"))
    if not wake_res.get("ok"):
        return {
            "ok": False,
            "action": act,
            "app_id": aid,
            "name": spec.name,
            "message": str(wake_res.get("message") or f"无法打开 {spec.name}"),
        }

    if act == "focus":
        return {
            "ok": True,
            "action": "focus",
            "app_id": aid,
            "name": spec.name,
            "message": f"已切换到 {spec.name}",
        }

    # Wait briefly if the app was just cold-launched so its window appears
    target_hwnd, target_title = _find_visible_window(
        title_keywords=spec.title_keywords,
        process_names=spec.process_names,
    )
    if not target_hwnd:
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            if stop_gate is not None and generation is not None and not stop_gate.is_valid(generation):
                raise ControlLockedError("急停已拦截分屏操作")
            time.sleep(0.25)
            target_hwnd, target_title = _find_visible_window(
                title_keywords=spec.title_keywords,
                process_names=spec.process_names,
            )
            if target_hwnd:
                break

    gap = 6
    left_w = (work_w - gap) // 2
    right_w = work_w - left_w - gap

    pilot_snapped = False
    target_snapped = False
    if pilot_hwnd:
        pilot_snapped = _move_window(pilot_hwnd, left, top, left_w, work_h, foreground=False)
    if target_hwnd:
        target_snapped = _move_window(target_hwnd, left + left_w + gap, top, right_w, work_h, foreground=True)

    if target_snapped:
        msg = f"已左右分屏：左侧「掌舵工作台」，右侧「{spec.name}」"
    else:
        msg = f"已启动 {spec.name}（窗口尚未就绪，待界面打开后再点一次即可自动分屏）"
    return {
        "ok": True,
        "action": "split",
        "app_id": aid,
        "name": spec.name,
        "pilot_snapped": pilot_snapped,
        "target_snapped": target_snapped,
        "target_title": target_title,
        "message": msg,
    }
