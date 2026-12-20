"""Unit tests for security classification, PIN hashing, DPAPI, rate limiter, and ntfy guard."""

from __future__ import annotations

import pytest

from pilot.config import PilotConfig, dpapi_protect, dpapi_unprotect
from pilot.notifier import Notifier, is_public_ntfy_host
from pilot.security import AuthRateLimiter, classify_command, hash_pin, verify_pin


def test_command_risk_classification() -> None:
    # Denied commands
    for cmd in [
        "format C:",
        "diskpart",
        "rm -rf /",
        "del /f /s /q C:\\Windows",
        "reg delete HKLM\\Software\\Test",
        "mimikatz sekurlsa",
        "Set-MpPreference -DisableRealtimeMonitoring $true",
    ]:
        r = classify_command(cmd)
        assert r.level == "denied", f"Expected denied for {cmd}, got {r}"

    # High-risk commands
    for cmd in [
        "关机",
        "重启电脑",
        "锁屏",
        "杀进程 notepad",
        "运行命令: dir",
        "powershell Get-Process",
        "清空回收站",
    ]:
        r = classify_command(cmd)
        assert r.level == "high", f"Expected high for {cmd}, got {r}"

    # Low-risk commands
    for cmd in ["打开记事本", "音量加", "静音", "播放暂停", "截屏"]:
        r = classify_command(cmd)
        assert r.level == "low", f"Expected low for {cmd}, got {r}"


def test_pin_hash_and_dpapi_roundtrip() -> None:
    salt, h = hash_pin("258970")
    assert verify_pin("258970", salt, h) is True
    assert verify_pin("000000", salt, h) is False

    secret = "pilot-secret-token-测试-123456"
    enc = dpapi_protect(secret)
    assert secret not in enc
    assert dpapi_unprotect(enc) == secret


def test_rate_limiter_lockout() -> None:
    rl = AuthRateLimiter(max_failures=3, window_s=60.0, lockout_s=30.0)
    assert rl.is_locked("1.2.3.4") == (False, 0)
    assert rl.record_failure("1.2.3.4") is False
    assert rl.record_failure("1.2.3.4") is False
    assert rl.record_failure("1.2.3.4") is True
    locked, retry = rl.is_locked("1.2.3.4")
    assert locked is True and retry > 0
    rl.record_success("1.2.3.4")
    assert rl.is_locked("1.2.3.4") == (False, 0)


@pytest.mark.asyncio
async def test_public_ntfy_is_blocked_by_default() -> None:
    assert is_public_ntfy_host("https://ntfy.sh") is True
    assert is_public_ntfy_host("https://ntfy.my-tailnet.ts.net") is False
    cfg = PilotConfig(ntfy_url="https://ntfy.sh", ntfy_topic="my-secret", allow_public_ntfy=False)
    n = Notifier(cfg)
    ok = await n.send("Title", "Secret body", {"kind": "confirm"})
    assert ok is False
    assert n.status()["public_blocked"] is True
