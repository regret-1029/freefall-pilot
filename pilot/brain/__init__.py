"""Freefall Brain supervisor package.

Package layout:
- `event_bus.py`  : Owner HMAC handshake proof helper + SSE `EventBus`
- `viewport.py`   : Viewport scoping, versioned frame barrier, adaptive capture, window watch
- `events.py`     : Inbound WebSocket event handlers + atomic Freefall confirm resolution
- `control.py`    : Loopback TCP control RPC, reconciliation, mode switching, tasks, and E-Stop
- `supervisor.py` : `BrainSupervisor` process lifecycle and WebSocket loop
"""

from __future__ import annotations

from .event_bus import (
    MEDIA_HEADER,
    OWNER_APP_ROLE,
    OWNER_BRAIN_ROLE,
    EventBus,
    compute_owner_proof,
)
from .supervisor import BrainSupervisor

__all__ = [
    "OWNER_APP_ROLE",
    "OWNER_BRAIN_ROLE",
    "MEDIA_HEADER",
    "compute_owner_proof",
    "EventBus",
    "BrainSupervisor",
]
