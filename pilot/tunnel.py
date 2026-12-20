"""Network discovery and HTTPS tunnel management (LAN, Tailscale detection, cloudflared)."""

from __future__ import annotations

import json
import logging
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .config import PilotConfig

logger = logging.getLogger("pilot.tunnel")

_CF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)


def detect_lan_ips() -> list[str]:
    """Return preferred private IPv4 addresses on this machine."""
    ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127."):
                ips.append(primary)
        finally:
            s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127.") and not ip.startswith("169.254."):
                ips.append(ip)
    except Exception:
        pass
    return ips


def detect_tailscale() -> dict[str, Any]:
    """Detect whether Tailscale is installed and connected, plus its *.ts.net DNS name."""
    exe = shutil.which("tailscale")
    if not exe:
        cand = Path(r"C:\Program Files\Tailscale\tailscale.exe")
        if cand.exists():
            exe = str(cand)
    if not exe:
        return {"installed": False, "connected": False, "dns_name": None, "ips": []}
    try:
        proc = subprocess.run(
            [exe, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"installed": True, "connected": False, "dns_name": None, "ips": []}
        data = json.loads(proc.stdout)
        self_node = data.get("Self") or {}
        dns = str(self_node.get("DNSName") or "").rstrip(".") or None
        ts_ips = [str(ip) for ip in (self_node.get("TailscaleIPs") or []) if ":" not in str(ip)]
        online = bool(data.get("BackendState") == "Running" and self_node.get("Online"))
        return {"installed": True, "connected": online, "dns_name": dns, "ips": ts_ips}
    except Exception as exc:
        return {"installed": True, "connected": False, "dns_name": None, "ips": [], "error": str(exc)}


class TunnelManager:
    """Manages optional cloudflared quick HTTPS tunnel pointing strictly at 127.0.0.1:<port>."""

    def __init__(self, cfg: PilotConfig) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._url: str | None = None
        self._state: str = "stopped"
        self._detail: str = ""

    def _find_cloudflared(self) -> Path | None:
        cand = self.cfg.cloudflared_path()
        if cand.exists():
            return cand
        w = shutil.which("cloudflared")
        return Path(w) if w else None

    @property
    def active_public_url(self) -> str | None:
        with self._lock:
            return self._url if self._state == "running" else None

    def preferred_base_url(self) -> str:
        ts = detect_tailscale()
        if ts.get("connected") and ts.get("dns_name"):
            return f"https://{ts['dns_name']}"
        pub = self.active_public_url
        if pub:
            return pub
        ips = detect_lan_ips()
        if self.cfg.host == "0.0.0.0" and ips:
            return f"http://{ips[0]}:{self.cfg.port}"
        return f"http://127.0.0.1:{self.cfg.port}"

    def info(self) -> dict[str, Any]:
        with self._lock:
            proc_alive = self._proc is not None and self._proc.poll() is None
            if not proc_alive and self._state in ("starting", "running"):
                self._state = "stopped"
                self._url = None
            cf_path = self._find_cloudflared()
            return {
                "cloudflared_available": cf_path is not None,
                "cloudflared_path": str(cf_path) if cf_path else None,
                "state": self._state,
                "url": self._url,
                "detail": self._detail,
                "public_tunnel_active": self._state == "running" and bool(self._url),
                "lan_ips": detect_lan_ips(),
                "tailscale": detect_tailscale(),
            }

    def start_cloudflared(self, wait_s: float = 15.0) -> dict[str, Any]:
        exe = self._find_cloudflared()
        if exe is None:
            with self._lock:
                self._state = "error"
                self._detail = "cloudflared.exe not found"
            return self.info()

        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._url:
                return self.info()
            self._stop_locked()
            self._state = "starting"
            self._url = None
            self._detail = "Starting cloudflared quick tunnel..."
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._proc = subprocess.Popen(
                [str(exe), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.cfg.port}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            proc = self._proc

        found_event = threading.Event()

        def _reader() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                m = _CF_URL_RE.search(line)
                if m:
                    with self._lock:
                        self._url = m.group(0)
                        self._state = "running"
                        self._detail = "Cloudflare Quick Tunnel active"
                    found_event.set()
            with self._lock:
                if self._proc is proc:
                    if self._state == "starting":
                        self._state = "error"
                        self._detail = "cloudflared exited before producing a URL"
                    elif self._state == "running":
                        self._state = "stopped"
                        self._url = None
            found_event.set()

        threading.Thread(target=_reader, name="cloudflared-reader", daemon=True).start()
        found_event.wait(timeout=wait_s)
        return self.info()

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._url = None
        self._state = "stopped"
        self._detail = ""

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_locked()
        return self.info()
