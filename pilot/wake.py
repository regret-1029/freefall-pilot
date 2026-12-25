"""Cold-boot AI app wake bar, Win32 window focus, Unicode clipboard, and GUI window relay."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .stop_gate import StopGate
from .win_input import WinInputInjector

logger = logging.getLogger("pilot.wake")

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
SW_RESTORE = 9


@dataclass(frozen=True)
class WakeAppSpec:
    app_id: str
    name: str
    short_label: str
    launch_type: str  # "exe" | "startapp"
    target: str
    process_names: tuple[str, ...]
    title_keywords: tuple[str, ...]
    index_names: tuple[str, ...] = ()


DEFAULT_WAKE_APPS: list[WakeAppSpec] = [
    WakeAppSpec(
        app_id="antigravity",
        name="Antigravity",
        short_label="Antigravity",
        launch_type="exe",
        target=str(Path.home() / "AppData" / "Local" / "Programs" / "antigravity" / "Antigravity.exe"),
        process_names=("antigravity.exe",),
        title_keywords=("antigravity",),
        index_names=("antigravity",),
    ),
    WakeAppSpec(
        app_id="gemini",
        name="Gemini 桌面端",
        short_label="Gemini",
        launch_type="exe",
        target=str(Path.home() / "AppData" / "Local" / "Google" / "Gemini" / "Gemini.exe"),
        process_names=("gemini.exe",),
        title_keywords=("gemini",),
        index_names=("gemini",),
    ),
    WakeAppSpec(
        app_id="chatgpt",
        name="ChatGPT / Codex",
        short_label="ChatGPT",
        launch_type="startapp",
        target="OpenAI.Codex_2p2nqsd0c76g0!App",
        process_names=("chatgpt.exe", "codex.exe"),
        title_keywords=("chatgpt", "codex"),
        index_names=("chatgpt", "codex"),
    ),
    WakeAppSpec(
        app_id="dsh",
        name="DeepSeek Harness (DSH)",
        short_label="DeepSeek",
        launch_type="startapp",
        target="ai.deepseek.dsh.desktop",
        process_names=("dsh.exe", "dsh desktop.exe", "deepseek.exe"),
        title_keywords=("dsh", "deepseek"),
        index_names=("dsh desktop", "deepseek"),
    ),
    WakeAppSpec(
        app_id="workbuddy",
        name="WorkBuddy",
        short_label="WorkBuddy",
        launch_type="exe",
        target=str(Path.home() / "AppData" / "Local" / "Programs" / "WorkBuddy" / "WorkBuddy.exe"),
        process_names=("workbuddy.exe",),
        title_keywords=("workbuddy",),
        index_names=("workbuddy",),
    ),
    WakeAppSpec(
        app_id="doubao",
        name="豆包",
        short_label="豆包",
        launch_type="startapp",
        target="Doubao.ChatApp",
        process_names=("doubao.exe",),
        title_keywords=("豆包", "doubao"),
        index_names=("豆包", "doubao"),
    ),
    WakeAppSpec(
        app_id="ccswitch",
        name="CC Switch (云端加速代理)",
        short_label="云端代理",
        launch_type="startapp",
        target="com.ccswitch.desktop",
        process_names=("cc-switch.exe", "cc switch.exe", "ccswitch.exe"),
        title_keywords=("cc switch", "cc-switch"),
        index_names=("cc switch",),
    ),
    WakeAppSpec(
        app_id="ollama",
        name="Ollama 本地模型",
        short_label="本地模型",
        launch_type="exe",
        target="",
        process_names=("ollama.exe", "ollama app.exe"),
        title_keywords=("ollama",),
        index_names=("ollama",),
    ),
]


_monotonic = time.monotonic
_sleep = time.sleep


def _running_process_names() -> set[str]:
    if sys.platform != "win32":
        return set()
    try:
        proc = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="replace",
            timeout=3,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        names: set[str] = set()
        for line in proc.stdout.splitlines():
            if line.startswith('"'):
                parts = line.split('",')
                if parts:
                    names.add(parts[0].strip('"').lower())
        return names
    except Exception:
        return set()


def set_clipboard_text(text: str) -> bool:
    """Write UTF-16 text cleanly to the Windows clipboard."""
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    raw = (text + "\0").encode("utf-16-le")
    for _ in range(5):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        return False
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, raw, len(raw))
        finally:
            kernel32.GlobalUnlock(hmem)
        return bool(user32.SetClipboardData(CF_UNICODETEXT, hmem))
    finally:
        user32.CloseClipboard()


def get_foreground_window_info() -> tuple[int, str, str]:
    """Return (hwnd, title, process_exe_lower) for the actual current Windows foreground window."""
    if sys.platform != "win32":
        return 0, "", ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return 0, "", ""
    length = user32.GetWindowTextLengthW(hwnd)
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value

    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name = ""
    if pid.value:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if hproc:
            try:
                size = wintypes.DWORD(512)
                path_buf = ctypes.create_unicode_buffer(512)
                if kernel32.QueryFullProcessImageNameW(hproc, 0, path_buf, ctypes.byref(size)):
                    proc_name = Path(path_buf.value).name.lower()
            finally:
                kernel32.CloseHandle(hproc)
    return hwnd, title, proc_name


NEVER_RELAY_PROCS: frozenset[str] = frozenset({
    "weixin.exe", "wechat.exe", "qq.exe", "tim.exe", "dingtalk.exe",
    "feishu.exe", "lark.exe", "telegram.exe", "discord.exe", "slack.exe",
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe",
    "explorer.exe", "shellexperiencehost.exe", "searchhost.exe", "lockapp.exe",
    "windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "code.exe",
    "notepad.exe", "notepad++.exe",
})


def _matches_spec(spec: WakeAppSpec, title: str, proc_name: str) -> bool:
    tl = (title or "").lower()
    pl = (proc_name or "").lower()
    if pl and pl in NEVER_RELAY_PROCS:
        return False
    if pl and pl in spec.process_names:
        return True
    if tl and any(kw in tl for kw in spec.title_keywords):
        return True
    return False


def focus_window_by_keywords(title_keywords: tuple[str, ...]) -> tuple[bool, str]:
    """Find a visible top-level window matching any title keyword and bring it to foreground."""
    if sys.platform != "win32" or not title_keywords:
        return False, ""
    user32 = ctypes.windll.user32
    matches: list[tuple[int, str]] = []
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
        low = title.lower()
        if any(kw in low for kw in title_keywords):
            matches.append((hwnd, title))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    if not matches:
        return False, ""
    hwnd, title = matches[0]
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        # Attach thread input briefly to permit SetForegroundWindow cleanly
        fg = user32.GetForegroundWindow()
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        if fg_tid and fg_tid != cur_tid:
            user32.AttachThreadInput(fg_tid, cur_tid, True)
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if fg_tid and fg_tid != cur_tid:
                user32.AttachThreadInput(fg_tid, cur_tid, False)
        return True, title
    except Exception as exc:
        logger.debug("focus_window failed: %s", exc)
        return False, title


class WakeManager:
    """Cold-boot launcher and window relay for installed desktop AI apps."""

    def __init__(
        self,
        launcher_dir: Path,
        injector: WinInputInjector | None = None,
        stop_gate: StopGate | None = None,
    ) -> None:
        self.launcher_dir = launcher_dir
        self.injector = injector or WinInputInjector()
        self.stop_gate = stop_gate
        self.specs: dict[str, WakeAppSpec] = {s.app_id: s for s in DEFAULT_WAKE_APPS}
        self._indexed_cache: list[dict[str, Any]] | None = None

    def _load_indexed_apps(self) -> list[dict[str, Any]]:
        if self._indexed_cache is not None:
            return self._indexed_cache
        idx_path = self.launcher_dir / "indexed_apps.json"
        if not idx_path.exists():
            return []
        try:
            raw = json.loads(idx_path.read_text(encoding="utf-8-sig"))
            self._indexed_cache = raw if isinstance(raw, list) else raw.get("apps", [])
            return self._indexed_cache
        except Exception:
            return []

    def _resolve_target(self, spec: WakeAppSpec) -> tuple[str, str]:
        if spec.launch_type == "exe" and spec.target and Path(spec.target).exists():
            return "exe", spec.target
        if spec.app_id == "gemini":
            local_app = os.environ.get("LOCALAPPDATA", "")
            prog_files = os.environ.get("ProgramFiles", "")
            gemini_cands = [
                Path(local_app) / "Google" / "Gemini" / "Gemini.exe" if local_app else None,
                Path.home() / "AppData" / "Local" / "Google" / "Gemini" / "Gemini.exe",
                Path(prog_files) / "Google" / "Gemini" / "Gemini.exe" if prog_files else None,
            ]
            for cand in gemini_cands:
                if cand is not None and cand.exists():
                    return "exe", str(cand)
        if spec.app_id == "ollama":
            import shutil

            candidates: list[Path] = []
            which_ollama = shutil.which("ollama")
            if which_ollama:
                p = Path(which_ollama)
                candidates.append(p.with_name("ollama app.exe"))
                candidates.append(p)
            local_app = os.environ.get("LOCALAPPDATA", "")
            if local_app:
                candidates.append(Path(local_app) / "Programs" / "Ollama" / "ollama app.exe")
                candidates.append(Path(local_app) / "Programs" / "Ollama" / "ollama.exe")
            prog_files = os.environ.get("ProgramFiles", "")
            if prog_files:
                candidates.append(Path(prog_files) / "Ollama" / "ollama app.exe")
            for cand in candidates:
                if cand.exists():
                    return "exe", str(cand)
        # Fallback to indexed_apps.json
        for entry in self._load_indexed_apps():
            name = str(entry.get("name") or "").lower()
            if name in spec.index_names:
                lt = str(entry.get("launch_type") or entry.get("kind") or "exe")
                tgt = str(entry.get("target") or "")
                if tgt:
                    return lt, tgt
        return spec.launch_type, spec.target

    def list_apps(self) -> list[dict[str, Any]]:
        running_procs = _running_process_names()
        out: list[dict[str, Any]] = []
        for spec in self.specs.values():
            lt, tgt = self._resolve_target(spec)
            installed = (lt == "startapp" and bool(tgt)) or (lt == "exe" and bool(tgt) and Path(tgt).exists())
            running = any(p in running_procs for p in spec.process_names)
            out.append({
                "app_id": spec.app_id,
                "name": spec.name,
                "short_label": spec.short_label,
                "installed": installed,
                "running": running,
                "launch_type": lt,
            })
        return out

    def wake(self, app_id: str, *, generation: int | None = None) -> dict[str, Any]:
        spec = self.specs.get(app_id)
        if spec is None:
            raise KeyError(f"unknown wake app: {app_id}")

        def _guarded(fn: Any, *args: Any, **kwargs: Any) -> tuple[bool, Any]:
            if self.stop_gate is not None and generation is not None:
                return self.stop_gate.run_if_valid(generation, fn, *args, **kwargs)
            if self.stop_gate is not None and self.stop_gate.is_stopped:
                return False, None
            return True, fn(*args, **kwargs)

        # If window already exists, bring it forward first
        ok_f, res_f = _guarded(focus_window_by_keywords, spec.title_keywords)
        if not ok_f:
            return {"ok": False, "aborted": True, "app_id": app_id, "name": spec.name, "message": "急停已拦截应用唤醒"}
        focused, title = res_f
        if focused:
            return {"ok": True, "app_id": app_id, "name": spec.name, "action": "focused", "window": title}

        lt, tgt = self._resolve_target(spec)
        if sys.platform != "win32":
            return {"ok": False, "app_id": app_id, "name": spec.name, "message": "Windows only"}
        try:
            if lt == "startapp":
                ok_l, _ = _guarded(subprocess.Popen, ["explorer.exe", f"shell:AppsFolder\\{tgt}"], close_fds=True)
                if not ok_l:
                    return {"ok": False, "aborted": True, "app_id": app_id, "name": spec.name, "message": "急停已拦截应用启动"}
            elif lt == "exe":
                if not tgt or not Path(tgt).exists():
                    return {"ok": False, "app_id": app_id, "name": spec.name, "message": f"未找到程序：{tgt}"}
                ok_l, _ = _guarded(subprocess.Popen, [tgt], close_fds=True)
                if not ok_l:
                    return {"ok": False, "aborted": True, "app_id": app_id, "name": spec.name, "message": "急停已拦截应用启动"}
            else:
                ok_l, _ = _guarded(os.startfile, tgt)  # type: ignore[attr-defined]
                if not ok_l:
                    return {"ok": False, "aborted": True, "app_id": app_id, "name": spec.name, "message": "急停已拦截应用启动"}
            return {"ok": True, "app_id": app_id, "name": spec.name, "action": "launched", "target": tgt}
        except Exception as exc:
            return {"ok": False, "app_id": app_id, "name": spec.name, "message": str(exc)}

    def relay_instruction(
        self,
        app_id: str,
        text: str,
        *,
        auto_send: bool = True,
        generation: int | None = None,
    ) -> dict[str, Any]:
        """Wake/focus target AI desktop app, copy instruction to clipboard, and ONLY paste+send
        when GetForegroundWindow() strictly verifies the target app is genuinely in front AND
        the StopGate operation generation has not been invalidated by an Emergency Stop.
        """
        spec = self.specs.get(app_id)
        if spec is None:
            raise KeyError(f"unknown app: {app_id}")
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("instruction cannot be empty")

        gate = self.stop_gate
        gen = generation if generation is not None else (gate.generation if gate else 0)

        def _still_allowed() -> bool:
            return gate is None or gate.is_valid(gen)

        def _commit_combo(keys: list[str]) -> bool:
            if gate is None:
                self.injector.press_combo(keys)
                return True
            ok_run, _ = gate.run_if_valid(gen, self.injector.press_combo, keys)
            return ok_run

        lock_ctx = gate.relay_lock if gate is not None else None
        if lock_ctx is not None:
            lock_ctx.acquire()
        try:
            if not _still_allowed():
                return {
                    "ok": False,
                    "aborted": True,
                    "app_id": app_id,
                    "name": spec.name,
                    "foreground_verified": False,
                    "clipboard_copied": False,
                    "pasted": False,
                    "pasted_and_sent": False,
                    "message": "急停已生效，未启动窗口或复制文本",
                }

            wake_res = self.wake(app_id, generation=gen)
            if wake_res.get("aborted") or not _still_allowed():
                return {
                    "ok": False,
                    "aborted": True,
                    "app_id": app_id,
                    "name": spec.name,
                    "foreground_verified": False,
                    "clipboard_copied": False,
                    "pasted": False,
                    "pasted_and_sent": False,
                    "message": "急停已生效，已拦截窗口唤醒与后续发送",
                }
            if not wake_res.get("ok"):
                return wake_res

            # Wait up to 4.5s for window to appear and genuinely become the foreground window
            verified = False
            fg_title = ""
            fg_proc = ""
            deadline = _monotonic() + (4.5 if wake_res.get("action") == "launched" else 1.5)
            while _monotonic() < deadline:
                if not _still_allowed():
                    return {
                        "ok": False,
                        "aborted": True,
                        "app_id": app_id,
                        "name": spec.name,
                        "wake_action": wake_res.get("action"),
                        "foreground_verified": False,
                        "clipboard_copied": False,
                        "pasted": False,
                        "pasted_and_sent": False,
                        "message": "急停已拦截，已停止等待目标窗口并取消粘贴发送",
                    }
                focus_window_by_keywords(spec.title_keywords)
                time.sleep(0.2)
                if not _still_allowed():
                    return {
                        "ok": False,
                        "aborted": True,
                        "app_id": app_id,
                        "name": spec.name,
                        "wake_action": wake_res.get("action"),
                        "foreground_verified": False,
                        "clipboard_copied": False,
                        "pasted": False,
                        "pasted_and_sent": False,
                        "message": "急停已拦截，未执行复制或粘贴",
                    }
                _, fg_title, fg_proc = get_foreground_window_info()
                if _matches_spec(spec, fg_title, fg_proc):
                    verified = True
                    break

            if not _still_allowed():
                return {
                    "ok": False,
                    "aborted": True,
                    "app_id": app_id,
                    "name": spec.name,
                    "wake_action": wake_res.get("action"),
                    "foreground_verified": verified,
                    "clipboard_copied": False,
                    "pasted": False,
                    "pasted_and_sent": False,
                    "message": "急停已拦截，未复制或发送指令",
                }

            copied = set_clipboard_text(cleaned)
            if not _still_allowed():
                return {
                    "ok": False,
                    "aborted": True,
                    "app_id": app_id,
                    "name": spec.name,
                    "wake_action": wake_res.get("action"),
                    "foreground_verified": verified,
                    "clipboard_copied": copied,
                    "pasted": False,
                    "pasted_and_sent": False,
                    "message": "急停已拦截粘贴与回车（文字已写入剪贴板，未粘贴也未发送）",
                }

            if not copied:
                return {
                    "ok": False,
                    "aborted": False,
                    "app_id": app_id,
                    "name": spec.name,
                    "wake_action": wake_res.get("action"),
                    "foreground_verified": verified,
                    "clipboard_copied": False,
                    "pasted": False,
                    "pasted_and_sent": False,
                    "message": f"写入 Windows 剪贴板失败，未向 {spec.name} 发送任何内容",
                }

            if not auto_send:
                return {
                    "ok": True,
                    "aborted": False,
                    "app_id": app_id,
                    "name": spec.name,
                    "wake_action": wake_res.get("action"),
                    "foreground_verified": verified,
                    "clipboard_copied": True,
                    "pasted": False,
                    "pasted_and_sent": False,
                    "message": f"已复制到剪贴板，尚未发送（目标：{spec.name}）",
                }

            # HARD SAFETY GATE: never paste/enter if foreground window is NOT verified as target AI app!
            if not verified:
                cur_label = fg_title or fg_proc or "其他窗口"
                return {
                    "ok": False,
                    "aborted": False,
                    "app_id": app_id,
                    "name": spec.name,
                    "wake_action": wake_res.get("action"),
                    "foreground_verified": False,
                    "clipboard_copied": copied,
                    "pasted": False,
                    "pasted_and_sent": False,
                    "message": f"防误发已拦截：未能把 {spec.name} 切到最前面（当前前台仍是「{cur_label[:24]}」）。文字已复制到剪贴板，点屏幕切到窗口后粘贴即可。",
                }

            pasted = False
            sent = False
            if sys.platform == "win32":
                # Freshly launched Electron/desktop apps need an extra moment for the input box to mount
                time.sleep(1.0 if wake_res.get("action") == "launched" else 0.15)
                if not _still_allowed():
                    return {
                        "ok": False,
                        "aborted": True,
                        "app_id": app_id,
                        "name": spec.name,
                        "wake_action": wake_res.get("action"),
                        "foreground_verified": verified,
                        "clipboard_copied": True,
                        "pasted": False,
                        "pasted_and_sent": False,
                        "message": "急停已拦截粘贴与回车（未发送）",
                    }
                _, fg_title1, fg_proc1 = get_foreground_window_info()
                if not _matches_spec(spec, fg_title1, fg_proc1):
                    return {
                        "ok": False,
                        "aborted": False,
                        "app_id": app_id,
                        "name": spec.name,
                        "wake_action": wake_res.get("action"),
                        "foreground_verified": False,
                        "clipboard_copied": True,
                        "pasted": False,
                        "pasted_and_sent": False,
                        "message": f"粘贴前前台窗口已切换为「{(fg_title1 or fg_proc1)[:24]}」，已拦截粘贴与回车",
                    }
                if not _commit_combo(["ctrl", "v"]):
                    return {
                        "ok": False,
                        "aborted": True,
                        "app_id": app_id,
                        "name": spec.name,
                        "wake_action": wake_res.get("action"),
                        "foreground_verified": verified,
                        "clipboard_copied": True,
                        "pasted": False,
                        "pasted_and_sent": False,
                        "message": "急停已拦截粘贴与回车（未发送）",
                    }
                pasted = True
                time.sleep(0.18)
                if not _still_allowed():
                    return {
                        "ok": False,
                        "aborted": True,
                        "app_id": app_id,
                        "name": spec.name,
                        "wake_action": wake_res.get("action"),
                        "foreground_verified": verified,
                        "clipboard_copied": True,
                        "pasted": True,
                        "pasted_and_sent": False,
                        "message": "急停已拦截回车（注意：文字可能已粘贴到目标输入框，未自动发送）",
                    }
                # Re-verify foreground right before pressing Enter!
                _, fg_title2, fg_proc2 = get_foreground_window_info()
                if _matches_spec(spec, fg_title2, fg_proc2):
                    if _commit_combo(["return"]):
                        sent = True
                    else:
                        return {
                            "ok": False,
                            "aborted": True,
                            "app_id": app_id,
                            "name": spec.name,
                            "wake_action": wake_res.get("action"),
                            "foreground_verified": verified,
                            "clipboard_copied": True,
                            "pasted": True,
                            "pasted_and_sent": False,
                            "message": "急停已拦截回车（注意：文字可能已粘贴到目标输入框，未自动发送）",
                        }

            return {
                "ok": sent,
                "aborted": False,
                "app_id": app_id,
                "name": spec.name,
                "wake_action": wake_res.get("action"),
                "foreground_verified": verified,
                "clipboard_copied": copied,
                "pasted": pasted,
                "pasted_and_sent": sent,
                "message": (
                    f"已尝试向「{spec.name}」发送指令，请查看电脑画面核实"
                    if sent
                    else "粘贴后前台窗口变化，为防误发已取消回车（文字可能已粘贴）"
                ),
            }
        finally:
            if lock_ctx is not None:
                lock_ctx.release()
