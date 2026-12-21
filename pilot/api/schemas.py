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
    mode: str | None = None
    provider: str | None = None
    attach_screenshot: bool = False
    attachment_frame_token: str | None = None
    attachment_frame_seq: int | None = None
    auto_send: bool = True
    parent_local_id: int | None = None
    resume_session_id: str | None = None
    request_id: str | None = None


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
