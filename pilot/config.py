"""Configuration management with Windows DPAPI secret storage."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import secrets
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_DATA_DIR = Path.home() / ".freefall-pilot"
DEFAULT_FREEFALL_DIR = Path.home() / ".freefall-app" / "PFiles64" / "Freefall"
DEFAULT_LAUNCHER_DIR = Path.home() / ".voice-ai-launcher"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def dpapi_protect(plaintext: str) -> str:
    """Encrypt a secret for the current Windows user via DPAPI (base64 encoded)."""
    if sys.platform != "win32":
        return "plain:" + base64.b64encode(plaintext.encode("utf-8")).decode("ascii")
    raw = plaintext.encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    out_blob = _DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob), "freefall-pilot", None, None, None, 0x01, ctypes.byref(out_blob)
    ):
        raise OSError("CryptProtectData failed")
    try:
        protected = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return "dpapi:" + base64.b64encode(protected).decode("ascii")
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(encoded: str) -> str:
    """Decrypt a DPAPI-protected secret."""
    if encoded.startswith("plain:"):
        return base64.b64decode(encoded[6:]).decode("utf-8")
    if not encoded.startswith("dpapi:"):
        return encoded
    if sys.platform != "win32":
        raise RuntimeError("Cannot decrypt DPAPI blob on non-Windows platform")
    raw = base64.b64decode(encoded[6:])
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    out_blob = _DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)
    ):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
    finally:
        kernel32.LocalFree(out_blob.pbData)


class PilotConfig(BaseModel):
    """Runtime configuration for freefall-pilot."""

    device_name: str = Field(default_factory=lambda: os.environ.get("COMPUTERNAME", "Windows-PC"))
    host: str = "127.0.0.1"
    port: int = 8790
    data_dir: str = str(DEFAULT_DATA_DIR)

    # Freefall brain settings (8769 avoids conflict with CAD Web Studio on 8765)
    freefall_dir: str = str(DEFAULT_FREEFALL_DIR)
    brain_port: int = 8769
    default_mode: str = "dry-run"  # Safety default: dry-run; user opts into drive
    allow_drive_mode: bool = True
    enforce_confirmations: bool = True
    provider_override: str | None = None
    decider_override: str | None = None

    # Capture & MJPEG
    capture_fps: float = 3.0
    capture_max_edge: int = 1280
    jpeg_quality: int = 60

    # Voice-AI-Launcher bridge (existing local asset)
    launcher_dir: str = str(DEFAULT_LAUNCHER_DIR)
    launcher_url: str = "http://127.0.0.1:8787"

    # Network exposure & safety guardrails
    public_tunnel_mode: bool = False  # True when exposed via cloudflared/VPS reverse tunnel
    disable_high_risk_on_public_tunnel: bool = True
    lan_bind_port: int | None = None  # Optional secondary LAN bind when explicitly enabled

    # Self-hosted ntfy (optional; NEVER use public ntfy.sh for screenshots/tokens)
    ntfy_url: str = ""
    ntfy_topic: str = ""
    ntfy_token_protected: str = ""
    allow_public_ntfy: bool = False

    # Multi-brain takeover settings
    default_agent: str = "codex"
    agent_workdir: str = ""  # Must be explicitly configured by user before Codex tasks run
    ollama_url: str = "http://127.0.0.1:11434"

    # GitHub Releases cloud auto-update (with China mirror failover + SHA-256 verification)
    update_repo: str = "regret-1029/freefall-pilot"
    auto_check_updates: bool = True
    update_mirrors: list[str] = Field(default_factory=list)
    codex_bin: str = ""
    agy_bin: str = ""
    codex_sandbox: str = "workspace-write"  # read-only | workspace-write | danger-full-access (requires 409 confirm)

    # Power management
    keep_awake_on_active: bool = True
    keep_awake_idle_release_s: int = 600

    # Security: PIN hash & internal tokens (protected at rest)
    pin_salt: str = ""
    pin_hash: str = ""
    internal_token_protected: str = ""
    stop_token_protected: str = ""
    cookie_secret_protected: str = ""

    # Deep links for heavy remote desktop handoff
    rustdesk_id: str = ""
    moonlight_host: str = ""

    # Independent Desktop Status Island (optional; works with zero Lume dependency)
    island_enabled: bool = False
    island_follow_lume: bool = True
    island_hide_when_captured: bool = True
    island_always_show_idle: bool = True
    island_style: str = "notch"  # notch (seamless top-bezel) | pill (floating liquid glass)

    # Desktop Voice Cockpit (J.A.R.V.I.S. brain, neural male TTS, progress broadcast & opt-in wake word)
    voice_tts_enabled: bool = True
    voice_preset: str = "jarvis"  # jarvis | yunxi | xiaoxiao | offline
    voice_user_title: str = "先生"
    voice_smart_route: bool = True
    voice_progress_broadcast: bool = True
    voice_auto_vad_stop: bool = True
    voice_wake_enabled: bool = False  # Strictly opt-in; never listens silently by default
    voice_global_hotkey_enabled: bool = True
    voice_followup_seconds: float = 12.0

    def resolved_data_dir(self) -> Path:
        p = Path(self.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def db_path(self) -> Path:
        return self.resolved_data_dir() / "pilot.sqlite"

    def freefall_python(self) -> Path:
        return Path(self.freefall_dir) / "brain" / "python" / "python.exe"

    def cloudflared_path(self) -> Path:
        return Path(self.launcher_dir) / "bin" / "cloudflared.exe"

    def get_internal_token(self) -> str:
        return dpapi_unprotect(self.internal_token_protected) if self.internal_token_protected else ""

    def get_stop_token(self) -> str:
        return dpapi_unprotect(self.stop_token_protected) if self.stop_token_protected else ""

    def get_cookie_secret(self) -> str:
        return dpapi_unprotect(self.cookie_secret_protected) if self.cookie_secret_protected else ""

    def get_ntfy_token(self) -> str:
        return dpapi_unprotect(self.ntfy_token_protected) if self.ntfy_token_protected else ""


def load_or_create_config(config_path: Path | None = None) -> tuple[PilotConfig, Path]:
    """Load config from disk, generating DPAPI-protected internal secrets on first run."""
    path = config_path or (DEFAULT_DATA_DIR / "config.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    raw: dict[str, Any] = {}
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    cfg = PilotConfig(**raw)
    dirty = not path.exists()

    if not cfg.internal_token_protected:
        cfg.internal_token_protected = dpapi_protect(secrets.token_urlsafe(32))
        dirty = True
    if not cfg.stop_token_protected:
        cfg.stop_token_protected = dpapi_protect(secrets.token_urlsafe(24))
        dirty = True
    if not cfg.cookie_secret_protected:
        cfg.cookie_secret_protected = dpapi_protect(secrets.token_urlsafe(32))
        dirty = True

    if dirty:
        save_config(cfg, path)
    return cfg, path


def save_config(cfg: PilotConfig, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(cfg.model_dump_json(indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
