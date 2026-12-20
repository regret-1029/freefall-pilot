"""Security primitives: risk classification, deny-list, PIN hashing, and rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from dataclasses import dataclass

PBKDF2_ITERATIONS = 200_000

# Commands unconditionally refused on pilot's own remote command surface.
DENY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("disk_format", re.compile(r"(?:\bformat\s+[a-z]:|\bdiskpart\b|\bbcdedit\b|\bcipher\s+/w\b)", re.I)),
    (
        "recursive_system_delete",
        re.compile(
            r"(rm\s+-rf\s+[/\\]|(?:del|erase)\s+(?:/[a-z]\s+)+c:\\|(?:rd|rmdir)\s+(?:/[sq]\s+)+c:\\|remove-item\s+.*c:\\windows)",
            re.I,
        ),
    ),
    ("registry_delete_hklm", re.compile(r"\breg\s+delete\s+(hklm|hkcr)\\", re.I)),
    (
        "credential_exfil",
        re.compile(r"\b(mimikatz|procdump\s+.*lsass|sekurlsa|reg\s+save\s+hklm\\sam)\b", re.I),
    ),
    ("disable_defender", re.compile(r"(Set-MpPreference\s+.*DisableRealtimeMonitoring|sc\s+(stop|delete)\s+WinDefend)", re.I)),
]

# High-risk commands on pilot's own command surface (require 409 confirmation + PIN).
HIGH_RISK_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("shell_exec", re.compile(r"(^(运行命令|执行命令|终端|命令|cmd|ps|powershell|shell)\s*[:： ]|\b(powershell|cmd\.exe|pwsh)\b)", re.I)),
    ("power_control", re.compile(r"(关机|重启|休眠|注销|锁屏|锁定屏幕|shutdown|restart|reboot|logoff)", re.I)),
    ("process_kill", re.compile(r"(杀进程|结束进程|强关|强制关闭|关闭进程|taskkill|stop-process|\bkill\b)", re.I)),
    ("file_delete", re.compile(r"(删除文件|清空回收站|\bdel\b|\brm\b|remove-item)", re.I)),
]


@dataclass(frozen=True)
class CommandRisk:
    level: str  # "denied" | "high" | "low"
    rule: str
    reason: str


def classify_command(text: str) -> CommandRisk:
    """Classify a command destined for pilot's own command engine (NOT Freefall internals)."""
    cleaned = (text or "").strip()
    if not cleaned:
        return CommandRisk("denied", "empty", "Empty command")
    for name, pat in DENY_PATTERNS:
        if pat.search(cleaned):
            return CommandRisk("denied", name, f"Blocked by deny-list rule: {name}")
    for name, pat in HIGH_RISK_PATTERNS:
        if pat.search(cleaned):
            return CommandRisk("high", name, f"High-risk command ({name}) requires explicit confirmation")
    return CommandRisk("low", "standard", "Standard low-risk command")


def hash_pin(pin: str, salt: str | None = None) -> tuple[str, str]:
    """Hash a numeric/alphanumeric PIN with PBKDF2-HMAC-SHA256."""
    use_salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(use_salt), PBKDF2_ITERATIONS)
    return use_salt, dk.hex()


def verify_pin(pin: str, salt: str, expected_hash: str) -> bool:
    if not pin or not salt or not expected_hash:
        return False
    _, actual = hash_pin(pin, salt)
    return hmac.compare_digest(actual, expected_hash)


def constant_time_eq(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class AuthRateLimiter:
    """Per-IP sliding window failure rate limiter with temporary lockout."""

    def __init__(self, max_failures: int = 5, window_s: float = 60.0, lockout_s: float = 120.0) -> None:
        self.max_failures = max_failures
        self.window_s = window_s
        self.lockout_s = lockout_s
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    def is_locked(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            until = self._locked_until.get(key, 0.0)
            if now < until:
                return True, max(1, int(until - now))
            self._locked_until.pop(key, None)
            return False, 0

    def record_failure(self, key: str) -> bool:
        """Record an auth failure. Returns True if key just entered lockout."""
        now = time.monotonic()
        with self._lock:
            arr = [t for t in self._failures.get(key, []) if now - t <= self.window_s]
            arr.append(now)
            self._failures[key] = arr
            if len(arr) >= self.max_failures:
                self._locked_until[key] = now + self.lockout_s
                self._failures[key] = []
                return True
            return False

    def record_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)
