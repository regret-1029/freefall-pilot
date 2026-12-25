"""Modular FastAPI route groups and shared state for freefall-pilot."""

from __future__ import annotations

from .routes_admin import register_admin_routes
from .routes_orca import register_orca_routes
from .routes_remote import register_remote_routes
from .routes_tasks import register_task_routes
from .routes_workbench import register_workbench_routes
from .schemas import (
    CodexSandboxRequest,
    CommandRequest,
    ConfirmActionRequest,
    ModeSwitchRequest,
    PairRequest,
    SetPinRequest,
    TaskAcknowledgeRequest,
    TaskAnswerRequest,
    TaskCreateRequest,
    TouchInputRequest,
    TunnelActionRequest,
    ViewportRequest,
)
from .state import (
    COOKIE_NAME,
    DEFAULT_APK_PATH,
    WEB_DIR,
    AuthContext,
    PilotAppState,
    _apk_metadata,
    _client_ip,
    _is_https_request,
    _is_loopback_request,
    _resolve_apk_path,
)

__all__ = [
    "COOKIE_NAME",
    "DEFAULT_APK_PATH",
    "WEB_DIR",
    "AuthContext",
    "PilotAppState",
    "PairRequest",
    "TouchInputRequest",
    "ViewportRequest",
    "TaskCreateRequest",
    "TaskAnswerRequest",
    "TaskAcknowledgeRequest",
    "CodexSandboxRequest",
    "ConfirmActionRequest",
    "ModeSwitchRequest",
    "CommandRequest",
    "TunnelActionRequest",
    "SetPinRequest",
    "_apk_metadata",
    "_resolve_apk_path",
    "_client_ip",
    "_is_loopback_request",
    "_is_https_request",
    "register_admin_routes",
    "register_orca_routes",
    "register_task_routes",
    "register_remote_routes",
    "register_workbench_routes",
]
