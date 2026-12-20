"""Pluggable smart-brain takeover adapters (GPT/Codex CLI, Antigravity, Safe Foreground-Verified GUI Relay, Freefall).

Package layout:
- `discovery.py`   : Binary discovery (`codex.exe`, `agy.exe`) and process-tree killer
- `codex.py`       : Codex CLI streaming JSONL adapter with sandbox fencing
- `antigravity.py` : Antigravity ConversationService / agy CLI / window relay adapter
- `gui_relay.py`   : Foreground-verified window relay for DeepSeek / WorkBuddy / Doubao
- `router.py`      : `AgentRouter` orchestrator and authoritative global Emergency Stop
"""

from __future__ import annotations

import asyncio  # re-exported for test monkeypatching (`pilot.agents.asyncio.create_subprocess_exec`)

import httpx  # re-exported for test monkeypatching (`pilot.agents.httpx.AsyncClient`)

from ..desktop_actions import (
    detect_instant_desktop_action,
    execute_instant_desktop_action,
    wrap_antigravity_prompt,
)
from .discovery import _kill_pid_tree, discover_agy_bin, discover_codex_bin
from .router import AgentRouter

__all__ = [
    "asyncio",
    "httpx",
    "AgentRouter",
    "discover_codex_bin",
    "discover_agy_bin",
    "_kill_pid_tree",
    "detect_instant_desktop_action",
    "execute_instant_desktop_action",
    "wrap_antigravity_prompt",
]
