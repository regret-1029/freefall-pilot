"""CLI entrypoint for freefall-pilot."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from . import __version__
from .agents import discover_agy_bin, discover_codex_bin
from .asr import OfflineSenseVoiceWorker
from .config import PilotConfig, load_or_create_config, save_config
from .security import hash_pin
from .server import create_app
from .tunnel import detect_lan_ips, detect_tailscale


def _configure_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def _environment_warnings(cfg: PilotConfig) -> list[str]:
    warnings: list[str] = []
    wd = (cfg.agent_workdir or "").strip()
    if not wd or not Path(wd).exists() or not Path(wd).is_dir():
        warnings.append(
            "未配置有效的 agent_workdir：Codex 任务将拒绝执行。"
            "恢复方式：运行 `freefall-pilot set-workdir <目录路径>` 或启动时传 `--workdir <目录路径>`。"
        )
    if not discover_codex_bin(cfg.codex_bin):
        warnings.append(
            "未找到 codex.exe：GPT/Codex 任务不可用。恢复方式：安装 Codex CLI 并登录，或在配置中设置 codex_bin。"
        )
    if not cfg.freefall_python().exists():
        warnings.append(
            f"未找到 Freefall Brain（{cfg.freefall_python()}）：Freefall 视觉控屏与自动审批不可用，"
            "Codex / 窗口接力 / 实时看屏与手动遥控仍可使用。"
        )
    if not cfg.cloudflared_path().exists():
        warnings.append(
            "未找到 cloudflared.exe：外网 Cloudflare 一键穿透不可用，局域网 Wi-Fi 与 Tailscale 不受影响。"
        )
    if not OfflineSenseVoiceWorker(Path(cfg.launcher_dir)).available():
        warnings.append(
            "未检测到离线 SenseVoice 模型：手机语音转文字不可用，文字派发与触控遥控不受影响。"
        )
    return warnings


def cmd_serve(args: argparse.Namespace) -> int:
    _configure_logging(args.verbose)
    cfg_path = Path(args.config) if args.config else None
    cfg, path = load_or_create_config(cfg_path)

    if args.workdir:
        wd_path = Path(args.workdir).expanduser().resolve()
        if not wd_path.exists() or not wd_path.is_dir():
            print(f"Error: workdir does not exist or is not a directory: {wd_path}", file=sys.stderr)
            return 1
        cfg.agent_workdir = str(wd_path)
        save_config(cfg, path)
    if args.port:
        cfg.port = args.port
    if args.brain_port:
        cfg.brain_port = args.brain_port
    if args.provider:
        cfg.provider_override = args.provider
    if args.lan:
        cfg.host = "0.0.0.0"
    elif args.host:
        cfg.host = args.host

    app = create_app(cfg, path, spawn_brain=not args.no_brain)

    if args.tunnel:
        def _start_tunnel() -> None:
            time.sleep(1.5)
            info = app.state.pilot.tunnel.start_cloudflared()
            logging.getLogger("pilot.cli").info("Cloudflare tunnel: %s", info.get("url") or info.get("detail"))

        threading.Thread(target=_start_tunnel, daemon=True).start()

    if args.open_pair:
        def _open() -> None:
            time.sleep(1.5)
            webbrowser.open(f"http://127.0.0.1:{cfg.port}/pair")

        threading.Thread(target=_open, daemon=True).start()

    print(f"freefall-pilot v{__version__} starting on http://{cfg.host}:{cfg.port} (brain port {cfg.brain_port})")
    print(f"Config file       : {path}")
    print(f"Data & logs dir   : {cfg.resolved_data_dir()}")
    print(f"Local pairing page: http://127.0.0.1:{cfg.port}/pair")
    if cfg.host == "0.0.0.0":
        for ip in detect_lan_ips():
            print(f"LAN cockpit URL   : http://{ip}:{cfg.port}/")
    ts = detect_tailscale()
    if ts.get("connected"):
        print(f"Tailscale node    : {ts.get('dns_name')} ({', '.join(ts.get('ips') or [])})")
    for w in _environment_warnings(cfg):
        print(f"[提示] {w}")
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="warning" if not args.verbose else "info")
    return 0


def cmd_set_pin(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config) if args.config else None
    cfg, path = load_or_create_config(cfg_path)
    pin = args.pin or getpass.getpass("Enter new confirmation PIN (4-32 chars): ")
    if len(pin.strip()) < 4 or len(pin.strip()) > 32:
        print("Error: PIN must be 4-32 characters.", file=sys.stderr)
        return 1
    salt, h = hash_pin(pin.strip())
    cfg.pin_salt = salt
    cfg.pin_hash = h
    save_config(cfg, path)
    print(f"PIN updated and saved to {path}")
    return 0


def cmd_set_workdir(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config) if args.config else None
    cfg, path = load_or_create_config(cfg_path)
    wd = Path(args.path).expanduser().resolve()
    if not wd.exists() or not wd.is_dir():
        print(f"Error: directory does not exist: {wd}", file=sys.stderr)
        return 1
    cfg.agent_workdir = str(wd)
    save_config(cfg, path)
    print(f"agent_workdir updated to {wd} (saved to {path})")
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config) if args.config else None
    cfg, path = load_or_create_config(cfg_path)
    wd_raw = (cfg.agent_workdir or "").strip()
    wd_valid = bool(wd_raw) and Path(wd_raw).exists() and Path(wd_raw).is_dir()
    codex_p = discover_codex_bin(cfg.codex_bin)
    agy_p = discover_agy_bin(cfg.agy_bin)
    out = {
        "version": __version__,
        "config_path": str(path),
        "data_dir": str(cfg.resolved_data_dir()),
        "host": cfg.host,
        "port": cfg.port,
        "brain_port": cfg.brain_port,
        "default_mode": cfg.default_mode,
        "agent_workdir": wd_raw,
        "agent_workdir_valid": wd_valid,
        "pin_configured": bool(cfg.pin_hash),
        "codex_bin": str(codex_p) if codex_p else None,
        "agy_bin": str(agy_p) if agy_p else None,
        "freefall_python_exists": cfg.freefall_python().exists(),
        "cloudflared_exists": cfg.cloudflared_path().exists(),
        "offline_asr_available": OfflineSenseVoiceWorker(Path(cfg.launcher_dir)).available(),
        "lan_ips": detect_lan_ips(),
        "tailscale": detect_tailscale(),
        "warnings": _environment_warnings(cfg),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="freefall-pilot", description="Mobile cockpit for Freefall on Windows")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", help="Path to config.json (default: ~/.freefall-pilot/config.json)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="Run freefall-pilot daemon and Freefall brain supervisor")
    p_serve.add_argument("--host", default=None, help="Bind address (default from config: 127.0.0.1)")
    p_serve.add_argument("--lan", action="store_true", help="Bind 0.0.0.0 for LAN mobile access")
    p_serve.add_argument("--port", type=int, default=None, help="HTTP control port (default: 8790)")
    p_serve.add_argument("--brain-port", type=int, default=None, help="Freefall brain port (default: 8769)")
    p_serve.add_argument("--workdir", default=None, help="Explicit workspace directory for Codex tasks")
    p_serve.add_argument("--provider", default=None, help="Override Freefall provider (e.g. ollama:qwen3-vl:4b)")
    p_serve.add_argument("--tunnel", action="store_true", help="Auto-start cloudflared quick HTTPS tunnel")
    p_serve.add_argument("--open-pair", action="store_true", help="Open local /pair QR page in browser")
    p_serve.add_argument("--no-brain", action="store_true", help="Do not spawn freefall-brain subprocess")
    p_serve.add_argument("-v", "--verbose", action="store_true")
    p_serve.set_defaults(func=cmd_serve)

    p_pin = sub.add_parser("set-pin", help="Set or update confirmation PIN for high-risk actions")
    p_pin.add_argument("--pin", default=None, help="PIN value (omit to prompt interactively)")
    p_pin.set_defaults(func=cmd_set_pin)

    p_wd = sub.add_parser("set-workdir", help="Set explicit workspace directory for Codex tasks")
    p_wd.add_argument("path", help="Existing directory path on this Windows PC")
    p_wd.set_defaults(func=cmd_set_workdir)

    p_info = sub.add_parser("info", help="Print local environment and config summary")
    p_info.set_defaults(func=cmd_info)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
