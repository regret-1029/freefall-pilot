"""Tests for v0.9.2 Per-AI Real-Time Client Monitor & Loopback-Only API Privacy."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from pilot import client_monitor as cm
from pilot.config import PilotConfig
from pilot.server import create_app


def test_read_antigravity_live_parses_turns_and_collapses_tool_bursts(tmp_path: Path) -> None:
    log = tmp_path / "conv-12345678" / ".system_generated" / "logs" / "transcript.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {
            "type": "USER_INPUT",
            "created_at": "2026-12-26T01:00:00Z",
            "content": "<CONTEXT_SUMMARY>old summary</CONTEXT_SUMMARY>",
        },
        {
            "type": "USER_INPUT",
            "created_at": "2026-12-26T01:01:00Z",
            "content": "prefix\n<USER_REQUEST>\n看不到每个ai工具的客户端消息实时情况\n</USER_REQUEST>",
        },
        {
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-26T01:01:02Z",
            "model": "MODEL_TEST",
            "content": "",
            "tool_calls": [{"name": "read_file", "args": {}}],
        },
        {
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-26T01:01:05Z",
            "model": "MODEL_TEST",
            "content": "",
            "tool_calls": [{"name": "edit_file", "args": {}}],
        },
        {
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-26T01:01:10Z",
            "model": "MODEL_TEST",
            "content": "已经为你接入每个 AI 客户端的实时消息与窗口画面。",
            "tool_calls": [],
        },
    ]
    log.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

    res = cm.read_antigravity_live(brain_root=tmp_path, limit=12)
    assert res["found"] is True
    assert res["session_id"] == "conv-123"
    roles = [m["role"] for m in res["messages"]]
    assert "user" in roles
    assert "assistant" in roles
    user_msgs = [m["text"] for m in res["messages"] if m["role"] == "user"]
    assert user_msgs == ["看不到每个ai工具的客户端消息实时情况"]
    # Two consecutive tool calls collapsed into one status entry with step count
    status_msgs = [m["text"] for m in res["messages"] if m["role"] == "status"]
    assert any("连续 2 步工具操作" in s for s in status_msgs)
    assert "长对话上下文已自动压缩续接" in status_msgs
    assert res["preview"].startswith("已经为你接入每个 AI 客户端")


def test_read_codex_live_filters_injected_wrappers_and_tracks_busy(tmp_path: Path) -> None:
    log = tmp_path / "2026" / "12" / "26" / "rollout-2026-12-26-abcdef12.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {"type": "event_msg", "timestamp": "2026-12-26T01:00:00Z", "payload": {"type": "task_started"}},
        {
            "type": "response_item",
            "timestamp": "2026-12-26T01:00:01Z",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "# AGENTS.md instructions for repo"}],
            },
        },
        {
            "type": "response_item",
            "timestamp": "2026-12-26T01:00:02Z",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "修复登录接口空指针"}],
            },
        },
        {
            "type": "response_item",
            "timestamp": "2026-12-26T01:00:05Z",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "已修复空指针并补齐单元测试。"}],
            },
        },
    ]
    log.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

    res = cm.read_codex_live(sessions_root=tmp_path, limit=10)
    assert res["found"] is True
    assert res["state"] == "busy"
    assert res["label"] == "正在执行任务"
    assert [m["role"] for m in res["messages"]] == ["user", "assistant"]
    assert res["messages"][0]["text"] == "修复登录接口空指针"
    assert "已修复空指针" in res["messages"][1]["text"]


def test_build_client_live_summary_and_detail_for_gui_and_direct_agents(monkeypatch) -> None:
    monkeypatch.setattr(
        cm,
        "read_antigravity_live",
        lambda **kw: {
            "found": True,
            "state": "busy",
            "label": "正在思考/执行工具",
            "session_id": "abcd1234",
            "updated_ts": "2026-12-26T01:20:00+08:00",
            "preview": "正在编辑 desktop.html",
            "messages": [{"role": "assistant", "text": "正在编辑 desktop.html", "ts": "", "meta": "Antigravity", "status": "done", "source": "client"}],
        },
    )
    monkeypatch.setattr(
        cm,
        "read_codex_live",
        lambda **kw: {
            "found": False,
            "state": "idle",
            "label": "暂无本地会话",
            "session_id": "",
            "updated_ts": "",
            "preview": "",
            "messages": [],
        },
    )
    monkeypatch.setattr(
        cm,
        "find_ai_client_window",
        lambda aid, wake=None: (
            {"open": True, "minimized": False, "hwnd": 1001, "title": "豆包 - 对话", "width": 1200, "height": 800, "can_mirror": True}
            if aid == "doubao"
            else {"open": False, "minimized": False, "hwnd": 0, "title": "", "can_mirror": False}
        ),
    )

    tools = [
        {"id": "antigravity"},
        {"id": "codex"},
        {"id": "doubao"},
        {"id": "ollama"},
    ]
    tasks = [
        {
            "local_id": 9,
            "agent": "ollama",
            "text": "你好",
            "reply": "先生，我在。",
            "state": "done",
            "provider": "jarvis:qwen25",
            "created_ts": "2026-12-26T01:10:00+08:00",
            "updated_ts": "2026-12-26T01:10:03+08:00",
        }
    ]
    summary = cm.build_all_clients_live_summary(tools=tools, tasks=tasks, brain_snap={"connected": True, "label": "就绪"})
    assert summary["antigravity"]["live_state"] == "busy"
    assert summary["doubao"]["window_open"] is True
    assert summary["doubao"]["can_mirror"] is True
    assert summary["ollama"]["preview"].startswith("先生，我在。")

    detail_db = cm.build_client_live_detail("doubao", tasks=tasks)
    assert detail_db["is_gui_client"] is True
    assert detail_db["has_transcript"] is False
    assert detail_db["window"]["can_mirror"] is True

    detail_ol = cm.build_client_live_detail("ollama", tasks=tasks)
    assert detail_ol["is_gui_client"] is False
    assert detail_ol["has_transcript"] is True
    assert len(detail_ol["messages"]) == 2


def test_client_live_routes_strictly_loopback_only(tmp_path: Path, monkeypatch) -> None:
    cfg = PilotConfig(data_dir=str(tmp_path), enable_desktop_island=False, global_voice_hotkey=False)
    app = create_app(cfg, tmp_path / "config.json", spawn_brain=False)

    monkeypatch.setattr(
        "pilot.api.routes_workbench.capture_client_window_jpeg",
        lambda aid, wake=None: (b"\xff\xd8\xff\xe0MOCKJPEG", ""),
    )

    with TestClient(app) as client:
        # Loopback access succeeds
        r1 = client.get("/api/v1/workbench/clients/live")
        assert r1.status_code == 200
        assert r1.json()["ok"] is True

        r2 = client.get("/api/v1/workbench/clients/antigravity/live")
        assert r2.status_code == 200
        assert r2.json()["agent_id"] == "antigravity"

        r3 = client.get("/api/v1/workbench/clients/antigravity/preview.jpg")
        assert r3.status_code == 200
        assert r3.headers["content-type"].startswith("image/jpeg")
        assert r3.content.startswith(b"\xff\xd8")

        # Remote forwarded requests MUST be blocked with 403
        remote_hdr = {"x-forwarded-for": "203.0.113.9"}
        assert client.get("/api/v1/workbench/clients/live", headers=remote_hdr).status_code == 403
        assert client.get("/api/v1/workbench/clients/antigravity/live", headers=remote_hdr).status_code == 403
        assert client.get("/api/v1/workbench/clients/antigravity/preview.jpg", headers=remote_hdr).status_code == 403
