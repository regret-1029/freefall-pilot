"""Owner HMAC handshake helpers and in-memory SSE EventBus."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import struct
from collections import deque
from typing import Any

from ..ledger import utc_now_iso

# Exact constants from freefall/server/__init__.py & session.py
OWNER_APP_ROLE = b"freefall owner app\n"
OWNER_BRAIN_ROLE = b"freefall owner brain\n"
MEDIA_HEADER = struct.Struct(">BdI")  # kind (1=JPEG), ts (float64), seq (uint32)


def compute_owner_proof(token: str, role: bytes, nonce: str) -> str:
    return hmac.new(token.encode("utf-8"), role + nonce.encode("utf-8"), hashlib.sha256).hexdigest()


class EventBus:
    """In-memory ring buffer + async fan-out for SSE streams (supports Last-Event-ID)."""

    def __init__(self, maxlen: int = 400) -> None:
        self._seq = 0
        self._history: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._listeners: list[Any] = []

    def add_listener(self, cb: Any) -> None:
        if cb not in self._listeners:
            self._listeners.append(cb)

    def publish(self, event_type: str, **payload: Any) -> dict[str, Any]:
        self._seq += 1
        evt = {
            "v": 1,
            "seq": self._seq,
            "ts": utc_now_iso(),
            "type": event_type,
            **payload,
        }
        self._history.append(evt)
        for cb in list(self._listeners):
            try:
                cb(event_type, payload)
            except Exception:
                pass
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in self._subscribers:
            try:
                q.put_nowait(evt)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)
        return evt

    def subscribe(self, last_event_id: int | None = None) -> tuple[list[dict[str, Any]], asyncio.Queue[dict[str, Any]]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        backlog = [e for e in self._history if last_event_id is not None and e["seq"] > last_event_id]
        return backlog, q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        return list(self._history)[-limit:]
