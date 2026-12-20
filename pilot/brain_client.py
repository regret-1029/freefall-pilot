"""Backward-compatible facade for Freefall Brain supervisor and EventBus.

Implementation lives in focused submodules under `pilot/brain/`.
"""

from __future__ import annotations

import subprocess  # re-exported for test monkeypatching (`pilot.brain_client.subprocess.run`)

from .brain import (
    MEDIA_HEADER,
    OWNER_APP_ROLE,
    OWNER_BRAIN_ROLE,
    BrainSupervisor,
    EventBus,
    compute_owner_proof,
)
from .win_input import focus_window_by_hwnd  # re-exported for test monkeypatching

__all__ = [
    "subprocess",
    "focus_window_by_hwnd",
    "OWNER_APP_ROLE",
    "OWNER_BRAIN_ROLE",
    "MEDIA_HEADER",
    "compute_owner_proof",
    "EventBus",
    "BrainSupervisor",
]
