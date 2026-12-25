"""Network discovery and HTTPS tunnel management (LAN, Tailscale detection, cloudflared)."""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .config import PilotConfig

logger = logging.getLogger("pilot.tunnel")

_CF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)
_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_CLASH_FAKE_NET = ipaddress.ip_network("198.18.0.0/15")
_LINK_LOCAL_NET = ipaddress.ip_network("169.254.0.0/16")

_PROXY_ADAPTER_KEYWORDS = (
    "clash", "cfw", "mihomo", "meta", "v2ray", "sing-box", "singbox",
    "wintun", "nekoray", "flclash", "verge", "shadowsocks", "trojan", "utun",
)
_MESH_VPN_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("tailscale", "tailscale"),
    ("oray", "pgy"),
    ("pgy", "pgy"),
    ("easytier", "easytier"),
    ("zerotier", "zerotier"),
    ("wireguard", "wireguard"),
    ("wg", "wireguard"),
    ("headscale", "tailscale"),
)
_VM_ADAPTER_KEYWORDS = (
    "virtualbox", "vbox", "vmware", "hyper-v", "vethernet", "wsl", "docker", "npcap", "loopback",
)

_ADAPTER_CACHE_LOCK = threading.Lock()
_ADAPTER_CACHE_TS = 0.0
_ADAPTER_CACHE_VAL: list[dict[str, Any]] = []

_TS_CACHE_LOCK = threading.Lock()
_TS_CACHE_TS = 0.0
_TS_CACHE_VAL: dict[str, Any] | None = None


def is_cgnat_vpn_ip(ip: str) -> bool:
    try:
        return ipaddress.IPv4Address(ip) in _CGNAT_NET
    except ValueError:
        return False


def is_clash_fake_ip(ip: str) -> bool:
    try:
        return ipaddress.IPv4Address(ip) in _CLASH_FAKE_NET
    except ValueError:
        return False


def _match_mesh_provider(name: str, ip: str) -> str | None:
    low = (name or "").lower()
    for kw, provider in _MESH_VPN_KEYWORDS:
        if kw in low:
            return provider
    if is_cgnat_vpn_ip(ip):
        return "mesh_vpn"
    return None


def parse_windows_ipconfig(raw_text: str) -> list[dict[str, Any]]:
    """Parse `ipconfig` output into structured adapter dicts (name, ipv4s, has_gateway)."""
    adapters: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw_line in raw_text.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        if not raw_line[0].isspace() and line.endswith(":"):
            cur = {"name": line[:-1].strip(), "ipv4s": [], "has_gateway": False}
            adapters.append(cur)
            continue
        if cur is None:
            continue
        low = line.lower()
        if "ipv4" in low or ("ip address" in low and "ipv6" not in low):
            m = _IPV4_RE.search(line)
            if m:
                ip = m.group(1)
                if ip not in cur["ipv4s"]:
                    cur["ipv4s"].append(ip)
        elif "default gateway" in low or "默认网关" in line:
            if _IPV4_RE.search(line):
                cur["has_gateway"] = True
    return adapters


def _inspect_windows_adapters(*, ttl_s: float = 15.0) -> list[dict[str, Any]]:
    global _ADAPTER_CACHE_TS, _ADAPTER_CACHE_VAL
    if sys.platform != "win32":
        return []
    now = time.monotonic()
    with _ADAPTER_CACHE_LOCK:
        if _ADAPTER_CACHE_VAL and (now - _ADAPTER_CACHE_TS) < ttl_s:
            return list(_ADAPTER_CACHE_VAL)
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=3,
            check=False,
            creationflags=creationflags,
        )
        parsed = parse_windows_ipconfig(proc.stdout or "")
    except Exception:
        parsed = []
    with _ADAPTER_CACHE_LOCK:
        _ADAPTER_CACHE_TS = now
        _ADAPTER_CACHE_VAL = parsed
    return list(parsed)


def classify_local_networks(
    adapters: list[dict[str, Any]] | None = None,
    tailscale_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Separate real physical LAN IPs from mesh VPN IPs (Tailscale/PGY/EasyTier/ZeroTier) & proxy TUN."""
    ts = tailscale_info if tailscale_info is not None else detect_tailscale()
    ad_list = adapters if adapters is not None else _inspect_windows_adapters()

    lan_primary: list[str] = []
    lan_secondary: list[str] = []
    vpn_ips: list[str] = []
    vpn_provider: str | None = None

    # 1. Explicit Tailscale CLI IPv4 takes top priority for VPN remote reachability
    if ts.get("connected"):
        for tip in ts.get("ips") or []:
            if isinstance(tip, str) and "." in tip and not tip.startswith("127.") and tip not in vpn_ips:
                vpn_ips.append(tip)
                vpn_provider = vpn_provider or "tailscale"

    # 2. Classify OS network adapters cleanly
    for ad in ad_list:
        name = str(ad.get("name") or "")
        low = name.lower()
        has_gw = bool(ad.get("has_gateway"))
        is_proxy = any(k in low for k in _PROXY_ADAPTER_KEYWORDS)
        is_vm = any(k in low for k in _VM_ADAPTER_KEYWORDS)
        for ip in ad.get("ipv4s") or []:
            try:
                addr = ipaddress.IPv4Address(ip)
            except ValueError:
                continue
            if addr.is_loopback or addr in _LINK_LOCAL_NET or addr in _CLASH_FAKE_NET:
                continue
            mesh = _match_mesh_provider(name, ip)
            if mesh is not None and not is_proxy:
                if ip not in vpn_ips:
                    vpn_ips.append(ip)
                vpn_provider = vpn_provider or mesh
                continue
            if is_proxy:
                continue
            if has_gw and not is_vm and not ip.startswith("192.168.56."):
                if ip not in lan_primary:
                    lan_primary.append(ip)
            elif not is_vm and not ip.startswith("192.168.56."):
                if ip not in lan_secondary:
                    lan_secondary.append(ip)

    # 3. Cross-platform socket fallback when no adapter list is available
    fallback_ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127."):
                fallback_ips.append(primary)
        finally:
            s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in fallback_ips and not ip.startswith("127.") and not ip.startswith("169.254."):
                fallback_ips.append(ip)
    except Exception:
        pass

    for ip in fallback_ips:
        if is_clash_fake_ip(ip):
            continue
        if is_cgnat_vpn_ip(ip):
            if ip not in vpn_ips:
                vpn_ips.append(ip)
            vpn_provider = vpn_provider or "mesh_vpn"
            continue
        if ip in lan_primary or ip in lan_secondary or ip in vpn_ips:
            continue
        if ip.startswith("192.168.56."):
            continue
        if not lan_primary:
            lan_primary.append(ip)
        else:
            lan_secondary.append(ip)

    lan_ips = lan_primary + [x for x in lan_secondary if x not in lan_primary]
    return {
        "lan_ips": lan_ips,
        "vpn_ips": vpn_ips,
        "vpn_provider": vpn_provider,
        "tailscale": ts,
    }


def detect_lan_ips() -> list[str]:
    """Return preferred real physical LAN IPv4 addresses (excluding Clash TUN & VirtualBox host-only)."""
    info = classify_local_networks()
    return list(info["lan_ips"])


def detect_tailscale(*, ttl_s: float = 15.0) -> dict[str, Any]:
    """Detect whether Tailscale is installed and connected, plus its *.ts.net DNS name."""
    global _TS_CACHE_TS, _TS_CACHE_VAL
    now = time.monotonic()
    if ttl_s > 0:
        with _TS_CACHE_LOCK:
            if _TS_CACHE_VAL is not None and (now - _TS_CACHE_TS) < ttl_s:
                return dict(_TS_CACHE_VAL)

    exe = shutil.which("tailscale")
    if not exe:
        cand = Path(r"C:\Program Files\Tailscale\tailscale.exe")
        if cand.exists():
            exe = str(cand)
    if not exe:
        result: dict[str, Any] = {"installed": False, "connected": False, "dns_name": None, "ips": []}
    else:
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [exe, "status", "--json"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
                creationflags=creationflags,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                result = {"installed": True, "connected": False, "dns_name": None, "ips": []}
            else:
                data = json.loads(proc.stdout)
                self_node = data.get("Self") or {}
                dns = str(self_node.get("DNSName") or "").rstrip(".") or None
                ts_ips = [str(ip) for ip in (self_node.get("TailscaleIPs") or []) if ":" not in str(ip)]
                online = bool(data.get("BackendState") == "Running" and self_node.get("Online"))
                result = {"installed": True, "connected": online, "dns_name": dns, "ips": ts_ips}
        except Exception as exc:
            result = {"installed": True, "connected": False, "dns_name": None, "ips": [], "error": str(exc)}

    with _TS_CACHE_LOCK:
        _TS_CACHE_TS = now
        _TS_CACHE_VAL = dict(result)
    return dict(result)


class TunnelManager:
    """Manages optional cloudflared quick HTTPS tunnel pointing strictly at 127.0.0.1:<port>."""

    def __init__(self, cfg: PilotConfig) -> None:
        self.cfg = cfg
        self._lock = threading.RLock()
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

    def client_endpoints(self, *, net: dict[str, Any] | None = None, pub: str | None = None) -> dict[str, Any]:
        """Return structured LAN + Mesh VPN + Public URLs for automatic phone dual-URL sync."""
        net_info = net if net is not None else classify_local_networks()
        lan_ips: list[str] = net_info["lan_ips"]
        vpn_ips: list[str] = net_info["vpn_ips"]
        vpn_provider: str | None = net_info["vpn_provider"]
        public_url = pub if pub is not None else self.active_public_url

        bind_all = self.cfg.host == "0.0.0.0"
        lan_url = f"http://{lan_ips[0]}:{self.cfg.port}" if (bind_all and lan_ips) else None
        vpn_url = f"http://{vpn_ips[0]}:{self.cfg.port}" if (bind_all and vpn_ips) else None
        # Prefer active public HTTPS tunnel or direct mesh VPN IP (works immediately without tailscale serve)
        remote_url = public_url or vpn_url
        lan_candidates = [f"http://{ip}:{self.cfg.port}" for ip in lan_ips] if bind_all else []
        vpn_candidates = [f"http://{ip}:{self.cfg.port}" for ip in vpn_ips] if bind_all else []
        return {
            "lan_url": lan_url,
            "vpn_url": vpn_url,
            "vpn_provider": vpn_provider,
            "public_url": public_url,
            "remote_url": remote_url,
            "lan_candidates": lan_candidates,
            "vpn_candidates": vpn_candidates,
        }

    def preferred_base_url(self) -> str:
        ep = self.client_endpoints()
        # Public tunnel takes precedence when explicitly started; otherwise prefer fast local LAN (and auto-sync VPN!)
        if ep["public_url"]:
            return str(ep["public_url"])
        if ep["lan_url"]:
            return str(ep["lan_url"])
        if ep["vpn_url"]:
            return str(ep["vpn_url"])
        return f"http://127.0.0.1:{self.cfg.port}"

    def info(self) -> dict[str, Any]:
        with self._lock:
            proc_alive = self._proc is not None and self._proc.poll() is None
            if not proc_alive and self._state in ("starting", "running"):
                self._state = "stopped"
                self._url = None
            cf_path = self._find_cloudflared()
            pub = self._url if self._state == "running" else None
            net = classify_local_networks()
            ep = self.client_endpoints(net=net, pub=pub)
            return {
                "cloudflared_available": cf_path is not None,
                "cloudflared_path": str(cf_path) if cf_path else None,
                "state": self._state,
                "url": self._url,
                "detail": self._detail,
                "public_tunnel_active": self._state == "running" and bool(self._url),
                "lan_ips": net["lan_ips"],
                "vpn_ips": net["vpn_ips"],
                "vpn_provider": net["vpn_provider"],
                "tailscale": net["tailscale"],
                "endpoints": ep,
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
