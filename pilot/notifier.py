"""Pluggable push notification adapters (self-hosted ntfy with strict public-instance guard)."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import PilotConfig

logger = logging.getLogger("pilot.notifier")


def is_public_ntfy_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("ntfy.sh", "www.ntfy.sh")


class Notifier:
    """Publishes task/confirm alerts to a self-hosted ntfy instance (optional)."""

    def __init__(self, cfg: PilotConfig, *, base_url_provider: Any = None) -> None:
        self.cfg = cfg
        self._base_url_provider = base_url_provider
        self.last_status: dict[str, Any] = {"configured": False, "last_ok": None, "last_error": None}

    @property
    def configured(self) -> bool:
        return bool(self.cfg.ntfy_url.strip() and self.cfg.ntfy_topic.strip())

    def status(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "url": self.cfg.ntfy_url,
            "topic_set": bool(self.cfg.ntfy_topic),
            "public_blocked": is_public_ntfy_host(self.cfg.ntfy_url) and not self.cfg.allow_public_ntfy,
            **{k: v for k, v in self.last_status.items() if k != "configured"},
        }

    async def send(self, title: str, message: str, meta: dict[str, Any]) -> bool:
        if not self.configured:
            return False
        if is_public_ntfy_host(self.cfg.ntfy_url) and not self.cfg.allow_public_ntfy:
            msg = "Refused to publish to public ntfy.sh (use self-hosted ntfy inside tailnet/VPS)"
            self.last_status = {"configured": True, "last_ok": False, "last_error": msg}
            logger.warning(msg)
            return False

        endpoint = f"{self.cfg.ntfy_url.rstrip('/')}/{self.cfg.ntfy_topic.lstrip('/')}"
        headers: dict[str, str] = {
            "Title": title[:120],
            "Priority": "urgent" if meta.get("priority") == "high" else "default",
            "Tags": self._tags_for(meta.get("kind", "")),
        }
        ntfy_tok = self.cfg.get_ntfy_token()
        if ntfy_tok:
            headers["Authorization"] = f"Bearer {ntfy_tok}"

        # Action buttons: View cockpit + Stop-only scoped HTTP action (NEVER full device token!)
        base_url = self._base_url_provider() if callable(self._base_url_provider) else ""
        if base_url and not is_public_ntfy_host(self.cfg.ntfy_url):
            actions: list[str] = [f"view, 打开驾驶舱, {base_url}"]
            stop_tok = self.cfg.get_stop_token()
            if stop_tok:
                actions.append(
                    f"http, 急停, {base_url.rstrip('/')}/api/v1/stop, method=POST, headers.X-Stop-Token={stop_tok}"
                )
            headers["Actions"] = "; ".join(actions)

        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.post(endpoint, content=message.encode("utf-8"), headers=headers)
                ok = 200 <= r.status_code < 300
                self.last_status = {
                    "configured": True,
                    "last_ok": ok,
                    "last_status_code": r.status_code,
                    "last_error": None if ok else r.text[:200],
                }
                return ok
        except Exception as exc:
            self.last_status = {"configured": True, "last_ok": False, "last_error": str(exc)}
            logger.warning("ntfy publish failed: %s", exc)
            return False

    @staticmethod
    def _tags_for(kind: str) -> str:
        return {
            "confirm": "warning,rotating_light",
            "needs_input": "speech_balloon",
            "completed": "white_check_mark",
            "stopped": "octagonal_sign",
            "stale": "question",
        }.get(kind, "robot")
