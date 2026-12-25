"""Unit & loopback UDP tests for HMAC-authenticated LAN discovery."""

from __future__ import annotations

import json
import socket
from pathlib import Path

from pilot.discovery import LanDiscoveryResponder, build_discovery_reply, compute_discovery_proof
from pilot.ledger import Ledger, sha256_hex


def test_discovery_reply_proves_token_hash_without_leaking_secrets() -> None:
    raw_token = "super-secret-device-token-xyz"
    token_hash = sha256_hex(raw_token)
    nonce = "abc1234567890def"
    req = json.dumps({"op": "discover", "nonce": nonce}).encode("utf-8")

    reply_bytes = build_discovery_reply(
        req,
        device_name="OFFICE-PC",
        http_port=8790,
        token_hashes=[token_hash],
        endpoints={
            "lan_url": "http://192.168.10.22:8790",
            "vpn_url": "http://172.16.10.20:8790",
            "remote_url": "http://172.16.10.20:8790",
            "lan_candidates": ["http://192.168.10.22:8790"],
            "vpn_candidates": ["http://172.16.10.20:8790"],
        },
    )
    assert reply_bytes is not None
    text = reply_bytes.decode("utf-8")
    assert raw_token not in text
    assert token_hash not in text

    data = json.loads(text)
    assert data["ok"] is True
    assert data["op"] == "discover_reply"
    assert data["nonce"] == nonce
    assert data["port"] == 8790
    assert data["lan_url"] == "http://192.168.10.22:8790"
    assert compute_discovery_proof(token_hash, nonce, 8790) in data["proofs"]


def test_discovery_rejects_malformed_or_revoked_devices(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.sqlite")
    try:
        ledger.register_device("dev_active", "PhoneA", "tok_active_111")
        ledger.register_device("dev_revoked", "PhoneB", "tok_revoked_222")
        ledger.revoke_device("dev_revoked")

        hashes = ledger.list_active_token_hashes()
        assert sha256_hex("tok_active_111") in hashes
        assert sha256_hex("tok_revoked_222") not in hashes

        assert build_discovery_reply(b"not-json", device_name="PC", http_port=8790, token_hashes=hashes, endpoints={}) is None
        assert build_discovery_reply(
            json.dumps({"op": "discover", "nonce": "short"}).encode(),
            device_name="PC",
            http_port=8790,
            token_hashes=hashes,
            endpoints={},
        ) is None
    finally:
        ledger.close()


def test_udp_responder_roundtrip_on_loopback() -> None:
    tok_hash = sha256_hex("phone-token-live-roundtrip")
    responder = LanDiscoveryResponder(
        http_port=8790,
        device_name="TEST-HOST",
        token_hashes_provider=lambda: [tok_hash],
        endpoints_provider=lambda: {
            "lan_url": "http://192.168.10.22:8790",
            "vpn_url": "http://172.16.10.20:8790",
            "remote_url": "http://172.16.10.20:8790",
            "lan_candidates": ["http://192.168.10.22:8790"],
            "vpn_candidates": ["http://172.16.10.20:8790"],
        },
        bind_host="127.0.0.1",
        udp_port=0,
    )
    assert responder.start() is True
    assert responder.actual_udp_port is not None
    try:
        nonce = "nonce0123456789ab"
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as cli:
            cli.settimeout(2.0)
            cli.sendto(json.dumps({"op": "discover", "nonce": nonce}).encode("utf-8"), ("127.0.0.1", responder.actual_udp_port))
            raw, _ = cli.recvfrom(2048)
        reply = json.loads(raw.decode("utf-8"))
        assert reply["ok"] is True
        assert reply["device_name"] == "TEST-HOST"
        assert compute_discovery_proof(tok_hash, nonce, 8790) in reply["proofs"]
    finally:
        responder.stop()
