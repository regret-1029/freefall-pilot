"""Pydantic request schemas for the freefall-pilot HTTP API."""

from __future__ import annotations

from pydantic import BaseModel


class PairRequest(BaseModel):
    invite: str
    device_name: str = "Mobile Browser"
    client: str = "web"  # "web" (HttpOnly cookie only) | "android" (also returns device+stop tokens for native app)


class TouchInputRequest(BaseModel):
    action: str  # click | double | right_click | move | move_rel | click_here | double_here | right_click_here | mouse_down_here | mouse_up_here | scroll | scroll_here | press | key_down | key_up | release_all | type | paste_text
    nx: float | None = None
    ny: float | None = None
    dx: int = 0
    dy: int = 0
    keys: list[str] = []
    key: str = ""
    text: str = ""
    button: str = "left"


class ViewportRequest(BaseModel):
    hwnd: int | None = None
    title: str | None = None
    focus: bool = True
    watch: bool | None = None
    quality: str | None = None  # smooth | hd | ultra


class TaskCreateRequest(BaseModel):
    text: str
    agent: str | None = None
    role: str | None = None
    requested_model: str | None = None
    mode: str | None = None
    provider: str | None = None
    attach_screenshot: bool = False
    attachment_frame_token: str | None = None
    attachment_frame_seq: int | None = None
    auto_send: bool = True
    parent_local_id: int | None = None
    resume_session_id: str | None = None
    request_id: str | None = None
    use_worktree: bool = False


class TaskAnswerRequest(BaseModel):
    answer: str
    attach_screenshot: bool = False
    attachment_frame_token: str | None = None
    attachment_frame_seq: int | None = None
    request_id: str | None = None


class TaskAcknowledgeRequest(BaseModel):
    resolution: str = "verified"  # verified | stopped
    note: str = ""


class CodexSandboxRequest(BaseModel):
    sandbox: str


class ConfirmActionRequest(BaseModel):
    approved: bool = True
    pin: str | None = None


class ModeSwitchRequest(BaseModel):
    mode: str


class CommandRequest(BaseModel):
    text: str


class TunnelActionRequest(BaseModel):
    action: str


class SetPinRequest(BaseModel):
    pin: str


class SetWorkdirRequest(BaseModel):
    workdir: str


class SelectAgentRequest(BaseModel):
    agent: str
    requested_model: str | None = None


class ToolConfigRequest(BaseModel):
    enabled: bool | None = None
    custom_path: str | None = None
    configured_model: str | None = None
    aliases: list[str] | None = None


class CustomToolRequest(BaseModel):
    name: str
    exe_path: str
    tool_id: str = ""
    aliases: list[str] = []
    role_desc: str = ""


class RolesUpdateRequest(BaseModel):
    roles: dict[str, str]
    serialize_same_workdir: bool | None = None


class VoiceResolveRequest(BaseModel):
    text: str
    apply_switch: bool = False
    voice_state: str | None = None  # optional desktop island hint: listening | transcribing | idle


class ClientDiagnosticsRequest(BaseModel):
    metrics: dict[str, object] = {}
    counters: dict[str, int] = {}
    error_category: str = ""


class IslandConfigRequest(BaseModel):
    enabled: bool | None = None
    follow_lume: bool | None = None
    hide_when_captured: bool | None = None
    always_show_idle: bool | None = None
    style: str | None = None


class WorkbenchSendRequest(BaseModel):
    text: str
    agent: str = ""
    role: str | None = None
    requested_model: str | None = None
    parent_local_id: int | None = None
    resume_session_id: str | None = None
    use_worktree: bool = False
    auto_send: bool = True
    request_id: str | None = None


class WorkbenchCompareRequest(BaseModel):
    text: str
    agents: list[str]
    models: dict[str, str] = {}
    use_worktree: bool = False
    request_id: str | None = None


class WorkbenchHandoffRequest(BaseModel):
    source_local_id: int
    target_agent: str
    instruction: str = ""
    requested_model: str | None = None
    use_worktree: bool = False
    request_id: str | None = None


class WindowDockRequest(BaseModel):
    app_id: str = ""
    action: str = "split"  # focus | split | restore


class WorktreeMergeRequest(BaseModel):
    commit_message: str = ""


class WorkbenchVoiceStopRequest(BaseModel):
    cancel: bool = False
    resolve_intent: bool = True
    auto_execute: bool = False
    smart_route: bool | None = None
    current_agent: str = ""


class WorkbenchVoiceConfigRequest(BaseModel):
    tts_enabled: bool | None = None
    voice_preset: str | None = None
    user_title: str | None = None
    smart_route: bool | None = None
    progress_broadcast: bool | None = None
    auto_vad_stop: bool | None = None
    wake_enabled: bool | None = None
    global_hotkey_enabled: bool | None = None
    followup_seconds: float | None = None


class WorkbenchVoiceSpeakRequest(BaseModel):
    text: str = ""
    stop: bool = False
