"""FastAPI control plane entrypoint for freefall-pilot.

Routes and runtime state are organized under `pilot/api/`:
- `pilot.api.schemas`       : Pydantic request contracts
- `pilot.api.state`         : `PilotAppState`, staged preview cache, `AuthContext`, APK provenance
- `pilot.api.routes_admin`  : Static UI, `/pair`, invites, PIN, tunnel, APK download, device revocation, audit
- `pilot.api.routes_tasks`  : Cockpit status, agents, tasks, E-Stop/resume, confirmations, modes, commands
- `pilot.api.routes_remote` : Viewport targeting, MJPEG/JPEG stream, manual input, file upload, ASR, SSE
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from . import __version__
from .api import (
    COOKIE_NAME,
    DEFAULT_APK_PATH,
    WEB_DIR,
    AuthContext,
    CodexSandboxRequest,
    CommandRequest,
    ConfirmActionRequest,
    ModeSwitchRequest,
    PairRequest,
    PilotAppState,
    SetPinRequest,
    TaskAcknowledgeRequest,
    TaskAnswerRequest,
    TaskCreateRequest,
    TouchInputRequest,
    TunnelActionRequest,
    ViewportRequest,
    _apk_metadata,
    _client_ip,
    _is_https_request,
    _is_loopback_request,
    _resolve_apk_path,
    register_admin_routes,
    register_orca_routes,
    register_remote_routes,
    register_task_routes,
    register_workbench_routes,
)
from .config import PilotConfig
from .wake import set_clipboard_text  # re-exported for test monkeypatching
from .win_input import set_clipboard_files  # re-exported for test monkeypatching

logger = logging.getLogger("pilot.server")
APK_PATH = DEFAULT_APK_PATH


def create_app(
    cfg: PilotConfig,
    config_path: Path,
    *,
    spawn_brain: bool = True,
    capture_fn: Any = None,
) -> FastAPI:
    state = PilotAppState(cfg, config_path, spawn_brain=spawn_brain, capture_fn=capture_fn)
    auth = AuthContext(state)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await state.brain.start()
        await state.start_status_cache()
        if cfg.host == "0.0.0.0":
            state.discovery.start()
        prewarm_task = None
        cloud_update_task = None
        if spawn_brain:
            import asyncio as _aio

            state.voice_hub.bind_loop(_aio.get_running_loop())
            if state.asr.available():
                prewarm_task = _aio.create_task(state.asr.prewarm(), name="asr-prewarm")
            if state.cfg.auto_check_updates:
                async def _cloud_update_loop() -> None:
                    await _aio.sleep(12.0)
                    while True:
                        try:
                            await state.check_cloud_updates_once(force=False)
                        except _aio.CancelledError:
                            raise
                        except Exception:
                            pass
                        await _aio.sleep(6 * 3600.0)

                cloud_update_task = _aio.create_task(_cloud_update_loop(), name="cloud-update-loop")
        try:
            yield
        finally:
            if prewarm_task is not None and not prewarm_task.done():
                prewarm_task.cancel()
            if cloud_update_task is not None and not cloud_update_task.done():
                cloud_update_task.cancel()
            await state.agents.shutdown()
            state.discovery.stop()
            state.island.stop_overlay()
            await state.stop_status_cache()
            state.voice_hub.shutdown()
            state.mic.cancel()
            state.tunnel.stop()
            await state.asr.close()
            await state.brain.stop()
            state.ledger.close()

    app = FastAPI(title="freefall-pilot", version=__version__, lifespan=lifespan)
    app.state.pilot = state

    register_admin_routes(app, state, auth)
    register_orca_routes(app, state, auth)
    register_task_routes(app, state, auth)
    register_remote_routes(app, state, auth)
    register_workbench_routes(app, state, auth)

    return app


__all__ = [
    "APK_PATH",
    "COOKIE_NAME",
    "WEB_DIR",
    "Path",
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
    "set_clipboard_text",
    "set_clipboard_files",
    "_apk_metadata",
    "_resolve_apk_path",
    "_client_ip",
    "_is_loopback_request",
    "_is_https_request",
    "create_app",
]
