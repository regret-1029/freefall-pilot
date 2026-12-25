"""Windows native desktop application & system-tray host for Freefall Pilot.

Architecture:
- Main thread      : Native Edge WebView2 desktop window (`pywebview`, BSD-3-Clause, uses OS WebView2 Runtime).
- Background thread: FastAPI / Uvicorn control plane (`http://127.0.0.1:8790` + LAN `0.0.0.0:8790`).
- Background thread: Windows system tray icon (`pystray`) with instant restore & quick controls.
- Background thread: Native 60fps Win32 layered Dynamic Island (`pilot.island`).
- Clicking window `X` minimizes cleanly to the system tray (phone stays connected!).
- Double-clicking `FreefallPilot.exe` when already running brings the existing native window to front
  via `POST /api/v1/desktop/show` instead of opening duplicate browser tabs.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import uvicorn
from PIL import Image, ImageDraw

from pilot import __version__
from pilot.config import load_or_create_config, save_config
from pilot.server import create_app

logger = logging.getLogger("pilot.tray")
TASK_NAME = "FreefallPilot"


def create_tray_image(size: int = 64) -> Image.Image:
    """Render the crisp Freefall Pilot maritime sailboat emblem matching Android PilotWordmark."""
    ss = 4 if size <= 64 else 2
    s = size * ss
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = max(2, s // 16)
    # Crisp porcelain-white rounded squircle badge matching mobile launcher icon
    draw.rounded_rectangle(
        (pad, pad, s - pad, s - pad),
        radius=s // 4,
        fill=(247, 248, 250, 255),
        outline=(210, 222, 238, 255),
        width=max(2, s // 32),
    )
    # Main sail (deep maritime ink #151B25 matching Android PilotWordmark)
    draw.polygon(
        [
            (s * 0.56, s * 0.16),
            (s * 0.50, s * 0.65),
            (s * 0.16, s * 0.69),
            (s * 0.34, s * 0.44),
        ],
        fill=(21, 27, 37, 255),
    )
    # Jib sail (ocean sapphire blue #4288EF matching Android PilotWordmark)
    draw.polygon(
        [
            (s * 0.61, s * 0.24),
            (s * 0.85, s * 0.67),
            (s * 0.56, s * 0.64),
        ],
        fill=(66, 136, 239, 255),
    )
    # Curved hull (maritime ink #151B25)
    draw.polygon(
        [
            (s * 0.14, s * 0.75),
            (s * 0.86, s * 0.73),
            (s * 0.72, s * 0.85),
            (s * 0.28, s * 0.85),
        ],
        fill=(21, 27, 37, 255),
    )
    return img.resize((size, size), Image.Resampling.LANCZOS)


def export_ico(dest: Path) -> None:
    """Export multi-resolution Windows .ico for PyInstaller executable & desktop window branding."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    base = create_tray_image(256)
    base.save(dest, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])


def _acquire_single_instance_mutex(port: int) -> Any | None:
    """Return mutex handle if this is the first instance for `port`, else None."""
    if sys.platform != "win32":
        return object()
    kernel32 = ctypes.windll.kernel32
    name = f"Local\\FreefallPilotTray_{port}"
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return object()
    ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def _wait_for_port(port: int, timeout_s: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                return True
        except OSError:
            time.sleep(0.12)
    return False


def _notify_running_instance_show(port: int) -> bool:
    """Ask an already-running FreefallPilot instance to restore & foreground its native desktop window."""
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/desktop/show",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return bool(data.get("shown"))
    except Exception:
        return False


def _is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        r = subprocess.run(
            ["schtasks", "/Query", "/TN", TASK_NAME],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return r.returncode == 0
    except Exception:
        return False


def _set_autostart(enable: bool) -> bool:
    """Toggle interactive user-logon scheduled task (NEVER a Windows Service)."""
    if sys.platform != "win32":
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if not enable:
        r = subprocess.run(
            ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
            check=False,
            creationflags=flags,
        )
        return r.returncode == 0

    if getattr(sys, "frozen", False):
        exe = str(Path(sys.executable).resolve())
        cmd_str = f'"{exe}" --start-minimized'
    else:
        exe = str(Path(sys.executable).resolve())
        cmd_str = f'"{exe}" -m pilot.tray --start-minimized'

    r = subprocess.run(
        [
            "schtasks",
            "/Create",
            "/TN",
            TASK_NAME,
            "/TR",
            cmd_str,
            "/SC",
            "ONLOGON",
            "/RL",
            "LIMITED",
            "/F",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=8,
        check=False,
        creationflags=flags,
    )
    return r.returncode == 0


def _pick_workdir_dialog(initial_dir: str = "") -> str | None:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(
            title="选择允许 Codex / AI 访问的项目工作目录",
            initialdir=initial_dir if (initial_dir and Path(initial_dir).exists()) else str(Path.home()),
        )
        root.destroy()
        return chosen.strip() if chosen else None
    except Exception as exc:
        logger.warning("Folder dialog failed: %s", exc)
        return None


def _setup_logging(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    log_file = data_dir / "pilot.log"
    handlers: list[logging.Handler] = [
        RotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
    ]
    if sys.stdout is not None and not getattr(sys, "frozen", False):
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _foreground_window_by_title(title: str) -> None:
    """Bring the native pywebview window cleanly to the foreground on Windows."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if hwnd:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="FreefallPilot", description="Freefall Pilot Windows Desktop & Tray Host")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json")
    parser.add_argument("--port", type=int, default=8790, help="HTTP server port (default 8790)")
    parser.add_argument("--brain-port", type=int, default=8769, help="Freefall brain port")
    parser.add_argument("--local-only", action="store_true", help="Bind 127.0.0.1 only instead of LAN 0.0.0.0")
    parser.add_argument("--no-brain", action="store_true", help="Disable Freefall brain even if installed")
    parser.add_argument("--no-browser", action="store_true", help="Start minimized to tray without popping main window")
    parser.add_argument("--start-minimized", action="store_true", help="Start silently in tray (click tray to open app)")
    parser.add_argument("--no-gui", action="store_true", help="Disable native desktop WebView2 window (tray-only fallback)")
    parser.add_argument("--no-tray", action="store_true", help="Run server without desktop GUI or tray (headless/CI)")
    parser.add_argument("--export-ico", type=Path, default=None, help="Export tray .ico file and exit")
    args = parser.parse_args(argv)

    if args.export_ico is not None:
        export_ico(args.export_ico)
        return 0

    cfg, cfg_path = load_or_create_config(args.config)
    cfg.port = int(args.port)
    cfg.brain_port = int(args.brain_port)
    cfg.host = "127.0.0.1" if args.local_only else "0.0.0.0"

    data_dir = cfg.resolved_data_dir()
    _setup_logging(data_dir)

    desktop_url = f"http://127.0.0.1:{cfg.port}/desktop"
    pair_url = f"http://127.0.0.1:{cfg.port}/pair"
    start_hidden = bool(args.start_minimized or args.no_browser)

    mutex = _acquire_single_instance_mutex(cfg.port)
    if mutex is None:
        logger.info("Freefall Pilot is already running on port %s; restoring desktop window", cfg.port)
        if not start_hidden:
            if not _notify_running_instance_show(cfg.port):
                webbrowser.open(desktop_url)
        return 0

    spawn_brain = (not args.no_brain) and cfg.freefall_python().exists()
    if not spawn_brain:
        logger.info("Running in portable/no-brain mode (Freefall Brain optional; screen, trackpad, WASD & agents ready)")

    app = create_app(cfg, cfg_path, spawn_brain=spawn_brain)
    uv_cfg = uvicorn.Config(
        app,
        host=cfg.host,
        port=cfg.port,
        log_level="info",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(uv_cfg)

    def _run_server() -> None:
        try:
            server.run()
        except Exception:
            logger.exception("Server exited unexpectedly")

    if args.no_tray:
        server.run()
        return 0

    srv_thread = threading.Thread(target=_run_server, name="pilot-uvicorn", daemon=True)
    srv_thread.start()

    pilot_state = getattr(app.state, "pilot", None)
    if pilot_state is not None:
        pilot_state.island.start_overlay(
            streaming_active_fn=lambda: bool(pilot_state.brain.active_mjpeg_viewers > 0),
            context_provider=pilot_state.island_live_context,
            action_handler=pilot_state.handle_island_action,
        )

    # Wait briefly for local HTTP server before opening the native desktop window
    _wait_for_port(cfg.port, timeout_s=8.0)

    # Export refreshed app icon into data_dir for native desktop window taskbar & titlebar icon
    ico_path = data_dir / "freefall-pilot-v2.ico"
    try:
        if not ico_path.exists():
            export_ico(ico_path)
    except Exception:
        pass

    webview_mod: Any = None
    if not args.no_gui and sys.platform == "win32":
        try:
            import webview as _wv

            webview_mod = _wv
        except Exception as exc:
            logger.warning("pywebview unavailable (%s); falling back to tray + browser mode", exc)

    autostart_state = {"enabled": _is_autostart_enabled()}
    shutdown_state = {"quitting": False, "hid_tip_shown": False}
    window_ref: dict[str, Any] = {"win": None}
    tray_ref: dict[str, Any] = {"icon": None}
    window_title = f"掌舵 · Freefall Pilot v{__version__}"

    def _show_desktop() -> None:
        win = window_ref.get("win")
        if win is not None:
            try:
                win.show()
                try:
                    win.restore()
                except Exception:
                    pass
                _foreground_window_by_title(window_title)
                return
            except Exception as exc:
                logger.warning("Failed to show native window: %s", exc)
        webbrowser.open(desktop_url)

    def _hide_desktop() -> None:
        win = window_ref.get("win")
        if win is not None:
            try:
                win.hide()
            except Exception:
                pass

    def _quit_all() -> None:
        if shutdown_state["quitting"]:
            return
        shutdown_state["quitting"] = True
        logger.info("Shutting down Freefall Pilot desktop host")
        if pilot_state is not None:
            pilot_state.island.stop_overlay()
        server.should_exit = True
        icon = tray_ref.get("icon")
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        win = window_ref.get("win")
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    if pilot_state is not None:
        pilot_state.set_show_desktop_callback(_show_desktop)

    # Build system tray icon (runs on background thread when native WebView2 owns the main thread)
    def _start_tray_loop() -> None:
        try:
            import pystray
        except ImportError:
            logger.warning("pystray not installed")
            return

        def _on_open_desktop(_icon: Any, _item: Any) -> None:
            _show_desktop()

        def _on_open_browser_pair(_icon: Any, _item: Any) -> None:
            webbrowser.open(pair_url)

        def _on_set_workdir(icon: Any, _item: Any) -> None:
            def _pick() -> None:
                chosen = _pick_workdir_dialog(cfg.agent_workdir)
                if chosen:
                    resolved = str(Path(chosen).resolve())
                    cfg.agent_workdir = resolved
                    save_config(cfg, cfg_path)
                    try:
                        icon.notify(f"工作目录已设置：{resolved}", "掌舵 · Freefall Pilot")
                    except Exception:
                        pass

            threading.Thread(target=_pick, name="pilot-pick-workdir", daemon=True).start()

        def _on_toggle_autostart(icon: Any, _item: Any) -> None:
            target = not autostart_state["enabled"]
            if _set_autostart(target):
                autostart_state["enabled"] = target
                try:
                    icon.notify("已开启登录自启" if target else "已取消登录自启", "掌舵 · Freefall Pilot")
                except Exception:
                    pass

        def _on_open_data_dir(_icon: Any, _item: Any) -> None:
            try:
                os.startfile(str(data_dir))  # type: ignore[attr-defined]
            except Exception:
                pass

        def _on_check_updates(icon: Any, _item: Any) -> None:
            def _run() -> None:
                try:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{cfg.port}/api/v1/updates/check",
                        data=b"{}",
                        headers={"Content-Type": "application/json"},
                    )
                    res = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8", errors="replace"))
                    cloud = res.get("cloud") or {}
                    if not cloud.get("ok"):
                        msg = cloud.get("error") or "暂未检测到云端发布版本"
                    elif cloud.get("pc_update_available"):
                        msg = f"发现电脑端新版本 v{cloud.get('latest_version')}！请在掌舵主界面「设备与设置」一键更新"
                        _show_desktop()
                    elif (cloud.get("apk_sync") or {}).get("synced"):
                        msg = f"已同步手机端新版本 v{cloud.get('latest_version')}，已向手机推送更新"
                    else:
                        msg = f"当前已是最新版本 v{__version__}"
                    try:
                        icon.notify(msg, "掌舵 · 云端更新")
                    except Exception:
                        pass
                except Exception as exc:
                    logger.warning("Tray cloud update check failed: %s", exc)

            threading.Thread(target=_run, name="pilot-check-updates", daemon=True).start()

        def _on_toggle_island(icon: Any, _item: Any) -> None:
            if pilot_state is None:
                return
            cur = bool(pilot_state.island.enabled)
            pilot_state.configure_island(enabled=not cur)
            try:
                icon.notify("已开启桌面灵动岛" if not cur else "已隐藏桌面灵动岛", "掌舵 · Freefall Pilot")
            except Exception:
                pass

        def _on_preview_island(_icon: Any, _item: Any) -> None:
            if pilot_state is None:
                return
            pilot_state.configure_island(enabled=True)
            pilot_state.island.trigger_preview()

        def _on_toggle_idle_pill(icon: Any, _item: Any) -> None:
            if pilot_state is None:
                return
            cur = bool(pilot_state.island.always_show_idle)
            pilot_state.configure_island(always_show_idle=not cur)
            try:
                icon.notify("灵动岛空闲常驻小胶囊已开启" if not cur else "已切换为仅活动时自动弹出", "掌舵 · Freefall Pilot")
            except Exception:
                pass

        def _on_toggle_follow_lume(icon: Any, _item: Any) -> None:
            if pilot_state is None:
                return
            cur = bool(pilot_state.island.follow_lume)
            pilot_state.configure_island(follow_lume=not cur)
            try:
                icon.notify("已开启 Lume 位置跟随" if not cur else "已切回顶部居中独立显示", "掌舵 · Freefall Pilot")
            except Exception:
                pass

        def _on_quit(_icon: Any, _item: Any) -> None:
            _quit_all()

        menu = pystray.Menu(
            pystray.MenuItem(f"掌舵 · Freefall Pilot v{__version__}", None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("打开掌舵主界面", _on_open_desktop, default=True),
            pystray.MenuItem("在浏览器中打开配对页", _on_open_browser_pair),
            pystray.MenuItem("检查云端更新 (GitHub Releases)", _on_check_updates),
            pystray.MenuItem("设置 Codex 工作目录...", _on_set_workdir),
            pystray.MenuItem(
                "桌面灵动岛",
                _on_toggle_island,
                checked=lambda _item: bool(pilot_state and pilot_state.island.enabled),
            ),
            pystray.MenuItem(
                "空闲常驻苹果迷你胶囊",
                _on_toggle_idle_pill,
                checked=lambda _item: bool(pilot_state and pilot_state.island.always_show_idle),
            ),
            pystray.MenuItem("预览灵动岛动效 (10 秒演示)", _on_preview_island),
            pystray.MenuItem(
                "跟随 Lume 位置（检测到时生效）",
                _on_toggle_follow_lume,
                checked=lambda _item: bool(pilot_state and pilot_state.island.follow_lume),
            ),
            pystray.MenuItem(
                "开机登录自启",
                _on_toggle_autostart,
                checked=lambda _item: autostart_state["enabled"],
            ),
            pystray.MenuItem("打开配置与日志目录", _on_open_data_dir),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出掌舵", _on_quit),
        )

        icon = pystray.Icon(
            "FreefallPilot",
            create_tray_image(64),
            f"掌舵 · Freefall Pilot v{__version__} (:{cfg.port})",
            menu,
        )
        tray_ref["icon"] = icon
        icon.run()

    def _handle_sig(_signum: int, _frame: Any) -> None:
        _quit_all()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    # Native Desktop Application Mode (pywebview Edge WebView2 on main thread + tray on background thread)
    if webview_mod is not None:
        class DesktopJsApi:
            def pick_folder(self, initial_dir: str = "") -> str:
                win = window_ref.get("win")
                if win is None:
                    return ""
                try:
                    start_dir = initial_dir if (initial_dir and Path(initial_dir).exists()) else str(Path.home())
                    res = win.create_file_dialog(webview_mod.FOLDER_DIALOG, directory=start_dir)
                    if res and len(res) > 0:
                        return str(res[0])
                except Exception as exc:
                    logger.warning("Native folder dialog failed: %s", exc)
                return ""

            def pick_exe(self) -> str:
                win = window_ref.get("win")
                if win is None:
                    return ""
                try:
                    res = win.create_file_dialog(
                        webview_mod.OPEN_DIALOG,
                        directory=str(Path.home()),
                        file_types=("可执行程序 (*.exe)", "所有文件 (*.*)"),
                    )
                    if res and len(res) > 0:
                        return str(res[0])
                except Exception as exc:
                    logger.warning("Native exe dialog failed: %s", exc)
                return ""

            def get_autostart(self) -> bool:
                val = _is_autostart_enabled()
                autostart_state["enabled"] = val
                return val

            def set_autostart(self, enabled: bool) -> bool:
                ok = _set_autostart(bool(enabled))
                if ok:
                    autostart_state["enabled"] = bool(enabled)
                return ok

            def open_data_dir(self) -> bool:
                try:
                    os.startfile(str(data_dir))  # type: ignore[attr-defined]
                    return True
                except Exception:
                    return False

            def hide_to_tray(self) -> bool:
                _hide_desktop()
                return True

            def quit_app(self) -> bool:
                threading.Thread(target=_quit_all, name="pilot-quit", daemon=True).start()
                return True

        tray_thread = threading.Thread(target=_start_tray_loop, name="pilot-tray", daemon=True)
        tray_thread.start()

        win = webview_mod.create_window(
            title=window_title,
            url=desktop_url,
            js_api=DesktopJsApi(),
            width=1200,
            height=760,
            min_size=(900, 600),
            resizable=True,
            hidden=start_hidden,
            background_color="#F4F7FB",
            text_select=True,
        )
        window_ref["win"] = win

        def _on_closing() -> bool:
            if shutdown_state["quitting"]:
                return True
            _hide_desktop()
            if not shutdown_state["hid_tip_shown"]:
                shutdown_state["hid_tip_shown"] = True
                icon = tray_ref.get("icon")
                if icon is not None:
                    try:
                        icon.notify("掌舵已最小化到右下角托盘继续运行，双击托盘图标可重新打开。", "掌舵 · Freefall Pilot")
                    except Exception:
                        pass
            return False

        win.events.closing += _on_closing

        storage_dir = data_dir / "webview2"
        storage_dir.mkdir(parents=True, exist_ok=True)
        try:
            webview_mod.start(
                gui="edgechromium",
                private_mode=False,
                storage_path=str(storage_dir),
                icon=str(ico_path) if ico_path.exists() else None,
            )
        except Exception as exc:
            logger.exception("Native WebView2 host failed (%s); keeping tray alive", exc)
            if not start_hidden:
                webbrowser.open(desktop_url)
            tray_thread.join()

        _quit_all()
        srv_thread.join(timeout=6.0)
        return 0

    # Fallback tray-only mode when --no-gui is requested or pywebview is not installed
    if not start_hidden:
        webbrowser.open(desktop_url)
    _start_tray_loop()
    server.should_exit = True
    srv_thread.join(timeout=6.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
