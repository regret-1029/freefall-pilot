"""HMAC-authenticated LAN UDP discovery responder for automatic DHCP IP self-healing.

Security model:
- Paired clients hold raw `device_token`; server stores `token_hash = sha256(device_token)`.
- Client sends a LAN broadcast packet with a fresh random `nonce` (never sends tokens).
- Server responds with `HMAC-SHA256(key=token_hash, msg="ffp-discover:<nonce>:<port>")[:32]`
  for each active (non-revoked) device plus its current LAN/VPN endpoints.
- Client verifies the proof against its own `sha256(device_token)` before adopting the
  discovered IP or sending `X-Pilot-Token`, preventing rogue-LAN token-stealing attacks.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import socket
import threading
from typing import Any, Callable

logger = logging.getLogger("pilot.discovery")

_NONCE_RE = re.compile(r"^[A-Za-z0-9_.-]{8,64}$")
MAX_PACKET_BYTES = 512


def compute_discovery_proof(token_hash: str, nonce: str, port: int) -> str:
    """Compute 32-hex-char HMAC proof proving possession of `token_hash` without revealing it."""
    msg = f"ffp-discover:{nonce}:{int(port)}".encode("utf-8")
    return hmac.new(token_hash.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]


def build_discovery_reply(
    raw_packet: bytes,
    *,
    device_name: str,
    http_port: int,
    token_hashes: list[str],
    endpoints: dict[str, Any],
) -> bytes | None:
    """Validate an incoming UDP discovery request and return JSON reply bytes, or None to ignore."""
    if not raw_packet or len(raw_packet) > MAX_PACKET_BYTES:
        return None
    try:
        req = json.loads(raw_packet.decode("utf-8", errors="strict"))
    except Exception:
        return None
    if not isinstance(req, dict) or req.get("op") != "discover":
        return None
    nonce = str(req.get("nonce") or "").strip()
    if not _NONCE_RE.match(nonce):
        return None
    if not token_hashes:
        return None

    proofs = [compute_discovery_proof(th, nonce, http_port) for th in token_hashes[:32] if th]
    if not proofs:
        return None

    payload = {
        "ok": True,
        "op": "discover_reply",
        "nonce": nonce,
        "device_name": device_name,
        "port": int(http_port),
        "lan_url": endpoints.get("lan_url") or "",
        "vpn_url": endpoints.get("vpn_url") or "",
        "remote_url": endpoints.get("remote_url") or "",
        "lan_candidates": list(endpoints.get("lan_candidates") or [])[:6],
        "vpn_candidates": list(endpoints.get("vpn_candidates") or [])[:6],
        "proofs": proofs,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class LanDiscoveryResponder:
    """Lightweight daemon UDP responder on `http_port + 1` (default 8791) for LAN IP healing."""

    def __init__(
        self,
        *,
        http_port: int,
        device_name: str,
        token_hashes_provider: Callable[[], list[str]],
        endpoints_provider: Callable[[], dict[str, Any]],
        bind_host: str = "0.0.0.0",
        udp_port: int | None = None,
    ) -> None:
        self.http_port = int(http_port)
        self.udp_port = int(udp_port) if udp_port is not None else (self.http_port + 1)
        self.device_name = device_name
        self._token_hashes_provider = token_hashes_provider
        self._endpoints_provider = endpoints_provider
        self.bind_host = bind_host
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.actual_udp_port: int | None = None

    def start(self) -> bool:
        if os.environ.get("PILOT_DISABLE_UDP_DISCOVERY") == "1":
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.settimeout(0.5)
            sock.bind((self.bind_host, self.udp_port))
            self._sock = sock
            self.actual_udp_port = int(sock.getsockname()[1])
        except OSError as exc:
            logger.debug("LAN discovery UDP bind skipped on %s:%s (%s)", self.bind_host, self.udp_port, exc)
            return False

        self._stop.clear()
        self._thread = threading.Thread(target=self._serve_loop, name="pilot-lan-discovery", daemon=True)
        self._thread.start()
        logger.info("LAN HMAC discovery listening on %s:%s", self.bind_host, self.actual_udp_port)
        return True

    def _serve_loop(self) -> None:
        sock = self._sock
        if sock is None:
            return
        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                hashes = self._token_hashes_provider()
                endpoints = self._endpoints_provider()
                reply = build_discovery_reply(
                    data,
                    device_name=self.device_name,
                    http_port=self.http_port,
                    token_hashes=hashes,
                    endpoints=endpoints,
                )
                if reply:
                    sock.sendto(reply, addr)
            except Exception as exc:
                logger.debug("LAN discovery reply error: %s", exc)

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
