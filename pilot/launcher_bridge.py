"""Bridge to the existing voice-ai-launcher (127.0.0.1:8787) and its 162-app catalog."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from .config import PilotConfig

logger = logging.getLogger("pilot.launcher_bridge")

_FAST_TIMEOUT = httpx.Timeout(connect=0.25, read=15.0, write=5.0, pool=1.0)
_STATUS_TIMEOUT = httpx.Timeout(connect=0.25, read=0.5, write=0.5, pool=0.5)


class LauncherBridge:
    """Proxies vetted system commands, transcription, and app launches to voice-ai-launcher."""

    def __init__(self, cfg: PilotConfig) -> None:
        self.cfg = cfg
        self.base_url = cfg.launcher_url.rstrip("/")
        self.launcher_dir = Path(cfg.launcher_dir)
        self._last_online: bool | None = None
        self._last_check_ts: float = 0.0

    def _read_launcher_token(self) -> str:
        cfg_path = self.launcher_dir / "config.json"
        if not cfg_path.exists():
            return ""
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            return str((data.get("remote") or {}).get("token") or "")
        except Exception:
            return ""

    def _headers(self) -> dict[str, str]:
        tok = self._read_launcher_token()
        return {"X-Token": tok} if tok else {}

    def _is_known_offline(self) -> bool:
        return self._last_online is False and (time.monotonic() - self._last_check_ts) < 15.0

    async def status(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=_STATUS_TIMEOUT) as client:
                r = await client.get(f"{self.base_url}/api/status", headers=self._headers())
                self._last_check_ts = time.monotonic()
                if r.status_code == 200:
                    self._last_online = True
                    data = r.json()
                    return {"online": True, "url": self.base_url, "detail": data}
                self._last_online = False
                return {"online": False, "url": self.base_url, "status_code": r.status_code}
        except Exception as exc:
            self._last_check_ts = time.monotonic()
            self._last_online = False
            return {"online": False, "url": self.base_url, "error": str(exc)}

    async def execute_command(self, text: str, *, confirm: bool = True) -> dict[str, Any]:
        """Forward an already risk-vetted command to voice-ai-launcher /api/command."""
        if self._is_known_offline():
            return {"ok": False, "message": f"voice-ai-launcher 不可达（{self.base_url}）：offline-cached"}
        try:
            async with httpx.AsyncClient(timeout=_FAST_TIMEOUT) as client:
                r = await client.post(
                    f"{self.base_url}/api/command",
                    headers=self._headers(),
                    json={"text": text, "confirm": confirm},
                )
                self._last_online = True
                self._last_check_ts = time.monotonic()
                return r.json()
        except Exception as exc:
            self._last_online = False
            self._last_check_ts = time.monotonic()
            return {"ok": False, "message": f"voice-ai-launcher 不可达（{self.base_url}）：{exc}"}

    async def transcribe_wav(self, wav_bytes: bytes) -> dict[str, Any]:
        """Call transcribe-only endpoint on voice-ai-launcher (NEVER auto-executes)."""
        if self._is_known_offline():
            return {"ok": False, "message": "语音转写服务不可达：offline-cached"}
        try:
            async with httpx.AsyncClient(timeout=_FAST_TIMEOUT) as client:
                r = await client.post(
                    f"{self.base_url}/api/transcribe",
                    headers={**self._headers(), "Content-Type": "audio/wav"},
                    content=wav_bytes,
                )
                self._last_online = True
                self._last_check_ts = time.monotonic()
                if r.status_code == 404:
                    return {"ok": False, "message": "voice-ai-launcher 尚未升级 /api/transcribe"}
                return r.json()
        except Exception as exc:
            self._last_online = False
            self._last_check_ts = time.monotonic()
            return {"ok": False, "message": f"语音转写服务不可达：{exc}"}

    def launch_indexed_app_sync(self, query: str) -> tuple[bool, str]:
        """Launch an app from voice-ai-launcher's indexed_apps.json (used by Freefall `open`)."""
        idx_path = self.launcher_dir / "indexed_apps.json"
        if not idx_path.exists():
            return False, "indexed_apps.json not found"
        try:
            raw = json.loads(idx_path.read_text(encoding="utf-8-sig"))
            apps = raw if isinstance(raw, list) else raw.get("apps", [])
        except Exception as exc:
            return False, f"failed reading app index: {exc}"

        q = query.strip().lower()
        if not q:
            return False, "empty query"

        best: dict[str, Any] | None = None
        for entry in apps:
            name = str(entry.get("name") or "").lower()
            aliases = [str(a).lower() for a in (entry.get("aliases") or [])]
            if q == name or q in aliases:
                best = entry
                break
        if best is None:
            for entry in apps:
                name = str(entry.get("name") or "").lower()
                aliases = [str(a).lower() for a in (entry.get("aliases") or [])]
                if q in name or any(q in a for a in aliases):
                    best = entry
                    break
        if best is None:
            return False, f"no indexed app matching '{query}'"

        target = str(best.get("target") or best.get("path") or "")
        kind = str(best.get("kind") or best.get("type") or "")
        name = str(best.get("name") or query)
        try:
            if sys.platform == "win32":
                if kind == "uwp" or (target and "!" in target and not Path(target).exists()):
                    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{target}"], close_fds=True)
                elif target:
                    os.startfile(target)  # type: ignore[attr-defined]
                else:
                    return False, f"app '{name}' has no launch target"
                return True, name
            return False, "non-windows"
        except Exception as exc:
            return False, f"launch '{name}' failed: {exc}"
