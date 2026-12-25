"""Windows system-tray desktop launcher for Freefall Pilot (zero-terminal portable EXE entrypoint)."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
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
    """Render the Freefall Pilot sailboat emblem cleanly for tray & EXE icons."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = max(2, size // 16)
    # Deep navy rounded badge
    draw.rounded_rectangle(
        (pad, pad, size - pad, size - pad),
        radius=size // 4,
        fill=(15, 23, 42, 255),
        outline=(56, 189, 248, 255),
        width=max(2, size // 24),
    )
    # Main sail (crisp white)
    draw.polygon(
        [
            (size * 0.50, size * 0.17),
            (size * 0.50, size * 0.67),
            (size * 0.22, size * 0.67),
        ],
        fill=(248, 250, 252, 255),
    )
    # Jib sail (cyan accent)
    draw.polygon(
        [
            (size * 0.55, size * 0.28),
            (size * 0.78, size * 0.67),
            (size * 0.55, size * 0.67),
        ],
        fill=(56, 189, 248, 255),
    )
    # Hull
    draw.polygon(
        [
            (size * 0.20, size * 0.72),
            (size * 0.80, size * 0.72),
            (size * 0.71, size * 0.83),
            (size * 0.29, size * 0.83),
        ],
        fill=(226, 232, 240, 255),
    )
    return img


def export_ico(dest: Path) -> None:
    """Export multi-resolution Windows .ico for PyInstaller executable branding."""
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
            time.sleep(0.15)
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
        cmd_str = f'"{exe}" --no-browser'
    else:
        exe = str(Path(sys.executable).resolve())
        cmd_str = f'"{exe}" -m pilot.tray --no-browser'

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="FreefallPilot", description="Freefall Pilot Windows Tray Host")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json")
    parser.add_argument("--port", type=int, default=8790, help="HTTP server port (default 8790)")
    parser.add_argument("--brain-port", type=int, default=8769, help="Freefall brain port")
    parser.add_argument("--local-only", action="store_true", help="Bind 127.0.0.1 only instead of LAN 0.0.0.0")
    parser.add_argument("--no-brain", action="store_true", help="Disable Freefall brain even if installed")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open /pair page on launch")
    parser.add_argument("--no-tray", action="store_true", help="Run server without system tray icon (headless/CI)")
    parser.add_argument("--export-ico", type=Path, default=None, help="Export tray .ico file and exit")
    args = parser.parse_args(argv)

    if args.export_ico is not None:
        export_ico(args.export_ico)
        return 0

    cfg, cfg_path = load_or_create_config(args.config)
    cfg.port = int(args.port)
    cfg.brain_port = int(args.brain_port)
    cfg.host = "127.0.0.1" if args.local_only else "0.0.0.0"

    _setup_logging(cfg.resolved_data_dir())

    pair_url = f"http://127.0.0.1:{cfg.port}/pair"
    mutex = _acquire_single_instance_mutex(cfg.port)
    if mutex is None:
        logger.info("Freefall Pilot is already running on port %s; opening %s", cfg.port, pair_url)
        if not args.no_browser:
            webbrowser.open(pair_url)
        return 0

    # Auto-detect Freefall Brain cleanly: never crash on fresh PCs without Freefall Desktop installed!
    spawn_brain = (not args.no_brain) and cfg.freefall_python().exists()
    if not spawn_brain:
        logger.info("Running in portable/no-brain mode (Freefall Brain optional; screen, trackpad, WASD & agents ready)")

    app = create_app(cfg, cfg_path, spawn_brain=spawn_brain)
    # In PyInstaller --windowed builds sys.stdout/stderr may be None; disable uvicorn default log_config
    # so uvicorn's DefaultFormatter never calls `.isatty()` on None!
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

    # Optional independent Desktop Status Island (never requires Lume; auto-excludes from capture)
    pilot_state = getattr(app.state, "pilot", None)
    if pilot_state is not None:
        pilot_state.island.start_overlay(
            streaming_active_fn=lambda: bool(pilot_state.brain.active_mjpeg_viewers > 0)
        )

    # Wait until HTTP port is listening, then open /pair automatically for effortless onboarding
    def _open_when_ready() -> None:
        if _wait_for_port(cfg.port, timeout_s=8.0) and not args.no_browser:
            webbrowser.open(pair_url)

    threading.Thread(target=_open_when_ready, name="pilot-open-pair", daemon=True).start()

    try:
        import pystray
    except ImportError:
        logger.warning("pystray not installed; running in headless foreground mode")
        try:
            srv_thread.join()
        except KeyboardInterrupt:
            server.should_exit = True
            srv_thread.join(timeout=5)
        return 0

    autostart_state = {"enabled": _is_autostart_enabled()}

    def _on_open_pair(icon: Any, _item: Any) -> None:
        webbrowser.open(pair_url)

    def _on_set_workdir(icon: Any, _item: Any) -> None:
        def _pick() -> None:
            chosen = _pick_workdir_dialog(cfg.agent_workdir)
            if chosen:
                resolved = str(Path(chosen).resolve())
                cfg.agent_workdir = resolved
                save_config(cfg, cfg_path)
                logger.info("Updated agent_workdir via tray dialog: %s", resolved)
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

    def _on_open_data_dir(icon: Any, _item: Any) -> None:
        try:
            os.startfile(str(cfg.resolved_data_dir()))  # type: ignore[attr-defined]
        except Exception:
            pass

    def _on_check_updates(icon: Any, _item: Any) -> None:
        def _run() -> None:
            import json as _json
            import urllib.request as _ur

            try:
                req = _ur.Request(f"http://127.0.0.1:{cfg.port}/api/v1/updates/check", data=b"{}", headers={"Content-Type": "application/json"})
                res = _json.loads(_ur.urlopen(req, timeout=20).read().decode("utf-8", errors="replace"))
                cloud = res.get("cloud") or {}
                if not cloud.get("ok"):
                    msg = cloud.get("error") or "暂未检测到云端发布版本"
                elif cloud.get("pc_update_available"):
                    msg = f"发现电脑端新版本 v{cloud.get('latest_version')}！已打开配对页，可点「一键更新电脑端」"
                    webbrowser.open(pair_url)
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
            icon.notify("已开启桌面状态条（灵动岛）" if not cur else "已隐藏桌面状态条", "掌舵 · Freefall Pilot")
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

    def _on_preview_island(icon: Any, _item: Any) -> None:
        if pilot_state is None:
            return
        pilot_state.configure_island(enabled=True)
        pilot_state.island.trigger_preview()

    def _on_quit(icon: Any, _item: Any) -> None:
        logger.info("Shutting down Freefall Pilot from tray menu")
        if pilot_state is not None:
            pilot_state.island.stop_overlay()
        server.should_exit = True
        icon.stop()

    def _handle_sig(_signum: int, _frame: Any) -> None:
        server.should_exit = True
        try:
            tray_icon.stop()
        except Exception:
            pass

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    menu = pystray.Menu(
        pystray.MenuItem(f"掌舵 · Freefall Pilot v{__version__}", None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("打开配对二维码 (/pair)", _on_open_pair, default=True),
        pystray.MenuItem("检查云端更新 (GitHub Releases)", _on_check_updates),
        pystray.MenuItem("设置 Codex 工作目录...", _on_set_workdir),
        pystray.MenuItem(
            "桌面状态条（灵动岛）",
            _on_toggle_island,
            checked=lambda _item: bool(pilot_state and pilot_state.island.enabled),
        ),
        pystray.MenuItem("预览灵动岛动效 (9 秒演示)", _on_preview_island),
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

    tray_icon = pystray.Icon(
        "FreefallPilot",
        create_tray_image(64),
        f"掌舵 · Freefall Pilot v{__version__} (:{cfg.port})",
        menu,
    )
    tray_icon.run()
    server.should_exit = True
    srv_thread.join(timeout=6.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
