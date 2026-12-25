"""Tests for v0.8.0 Desktop Voice Cockpit: Smart Demand Routing, Wake-Word Parsing,
Offline TTS Sanitization, Dynamic Island Voice Buttons, and Loopback Privacy Guards.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from pilot.config import PilotConfig
from pilot.island_renderer import IslandRenderer
from pilot.server import create_app
from pilot.tts import clean_text_for_tts
from pilot.voice_hub import plan_smart_voice_route, strip_wake_prefix


def _mock_tools() -> list[dict[str, Any]]:
    return [
        {"id": "codex", "name": "GPT / Codex", "short_name": "Codex", "available": True, "aliases": ["codex", "gpt"]},
        {"id": "ollama", "name": "Ollama", "short_name": "Ollama", "available": True, "aliases": ["ollama"]},
        {"id": "doubao", "name": "豆包", "short_name": "豆包", "available": True, "aliases": ["doubao", "豆包"]},
        {"id": "workbuddy", "name": "WorkBuddy", "short_name": "WorkBuddy", "available": True, "aliases": ["workbuddy", "办公搭子"]},
        {"id": "freefall", "name": "Freefall", "short_name": "Freefall", "available": True, "aliases": ["freefall"]},
        {"id": "antigravity", "name": "Antigravity", "short_name": "Antigravity", "available": True, "aliases": ["antigravity", "反重力"]},
    ]


def test_tts_clean_text_strips_markdown_and_code() -> None:
    raw = "### 排查结论\n主要发现 **2 个问题**：\n```python\nprint('secret')\n```\n请检查 [文档](https://example.com) 里的 `config.json`。"
    cleaned = clean_text_for_tts(raw, max_chars=180)
    assert "```" not in cleaned
    assert "https://" not in cleaned
    assert "**" not in cleaned
    assert "代码细节请看屏幕" in cleaned

    only_code = "```js\nconsole.log(1)\n```"
    assert "查看电脑屏幕" in clean_text_for_tts(only_code)


def test_wake_prefix_and_smart_demand_level_voice_routing() -> None:
    tools = _mock_tools()
    roles = {"coding": "codex", "writing": "doubao", "office": "workbuddy", "desktop": "freefall"}

    assert strip_wake_prefix("掌舵，打开网页版抖音") == (True, "打开网页版抖音")
    assert strip_wake_prefix("嘿小舵 帮我查代码") == (True, "帮我查代码")
    assert strip_wake_prefix("掌舵") == (True, "")
    assert strip_wake_prefix("今天天气不错") == (False, "今天天气不错")

    # 1. Standalone wake word & exit phrase
    r_wake = plan_smart_voice_route("掌舵", tools, roles)
    assert r_wake["kind"] == "wake_only" and "我在" in r_wake["spoken_ack"]

    r_end = plan_smart_voice_route("好了，退下吧", tools, roles)
    assert r_end["kind"] == "end_conversation"

    # 2. Instant desktop open/search ("掌舵，打开网页版抖音")
    r_dy = plan_smart_voice_route("掌舵，打开网页版抖音", tools, roles)
    assert r_dy["kind"] == "instant_desktop"
    assert r_dy["desktop_plan"]["url"] == "https://www.douyin.com"

    # 3. Direct built-in PC control
    r_vol = plan_smart_voice_route("调小音量", tools, roles)
    assert r_vol["kind"] == "builtin_pc_cmd"

    # 4. Demand-level AI routing without naming an AI
    r_code = plan_smart_voice_route("帮我检查一下 Python 代码报错的原因", tools, roles)
    assert r_code["kind"] == "delegate_ai" and r_code["target_agent"] == "codex"

    r_write = plan_smart_voice_route("帮我润色这段项目汇报文案", tools, roles)
    assert r_write["kind"] == "delegate_ai" and r_write["target_agent"] == "doubao"

    r_office = plan_smart_voice_route("帮我整理一下这个 Excel 表格", tools, roles)
    assert r_office["kind"] == "delegate_ai" and r_office["target_agent"] == "workbuddy"

    r_gui = plan_smart_voice_route("帮我点一下屏幕上的确定按钮", tools, roles)
    assert r_gui["kind"] == "delegate_ai" and r_gui["target_agent"] == "freefall"

    r_chat = plan_smart_voice_route("用大白话解释一下什么是量子纠缠", tools, roles)
    assert r_chat["kind"] == "delegate_ai" and r_chat["target_agent"] == "ollama"

    # 5. Explicit switch & E-Stop still take top priority
    r_sw = plan_smart_voice_route("切到豆包", tools, roles)
    assert r_sw["kind"] == "switch_agent" and r_sw["target_agent"] == "doubao"

    r_stop = plan_smart_voice_route("急停", tools, roles)
    assert r_stop["kind"] == "stop_takeover"


def test_dynamic_island_renders_voice_buttons_across_phases() -> None:
    renderer = IslandRenderer()
    # Idle expanded card has direct "toggle_voice" button + wake_active badge
    res_idle = renderer.render_frame(
        phase="idle",
        title="掌舵",
        subtitle="",
        tool_name="",
        pill_w=394,
        pill_h=148,
        scale=1.0,
        t=1.0,
        expand_ratio=1.0,
        available_ai_count=8,
        quick_agents=[("codex", "Codex", True), ("ollama", "Ollama", False)],
        wake_active=True,
        global_hotkey="Alt+Space",
    )
    idle_actions = {b.action for b in res_idle.buttons}
    assert {"toggle_voice", "open_desktop", "estop"}.issubset(idle_actions)

    # Listening expanded card has "stop_voice" + "cancel_voice"
    res_listen = renderer.render_frame(
        phase="listening",
        title="正在听你说话…",
        subtitle="说完按 Alt+Space",
        tool_name="",
        pill_w=394,
        pill_h=148,
        scale=1.0,
        t=1.2,
        expand_ratio=1.0,
    )
    listen_actions = {b.action for b in res_listen.buttons}
    assert {"stop_voice", "cancel_voice", "estop"}.issubset(listen_actions)

    # Speaking expanded card has "toggle_voice" (barge-in) + "stop_tts"
    res_speak = renderer.render_frame(
        phase="speaking",
        title="正在语音播报",
        subtitle="",
        tool_name="",
        pill_w=394,
        pill_h=148,
        scale=1.0,
        t=1.4,
        expand_ratio=1.0,
    )
    speak_actions = {b.action for b in res_speak.buttons}
    assert {"toggle_voice", "stop_tts", "open_desktop"}.issubset(speak_actions)


def test_voice_hub_api_config_toggle_and_loopback_privacy(tmp_path: Path, monkeypatch) -> None:
    cfg = PilotConfig(data_dir=str(tmp_path / "data"), voice_tts_enabled=False)
    app = create_app(cfg, tmp_path / "data" / "config.json", spawn_brain=False)

    # Prevent real OS TTS or hotkey spawns during unit test
    monkeypatch.setattr(app.state.pilot.voice_hub.tts, "prewarm", lambda: None)
    monkeypatch.setattr(app.state.pilot.voice_hub.tts, "speak", lambda *a, **kw: True)
    monkeypatch.setattr(app.state.pilot.voice_hub.hotkey, "start", lambda: "Alt+Space")
    monkeypatch.setattr(app.state.pilot.voice_hub.wake, "start", lambda: True)
    monkeypatch.setattr(app.state.pilot.asr, "available", lambda: True)

    with TestClient(app) as client:
        remote = {"X-Forwarded-For": "203.0.113.42"}
        assert client.post("/api/v1/workbench/voice/toggle", headers=remote).status_code == 403
        assert client.post("/api/v1/workbench/voice/config", json={"smart_route": False}, headers=remote).status_code == 403
        assert client.post("/api/v1/workbench/voice/speak", json={"text": "hi"}, headers=remote).status_code == 403

        r_cfg = client.post(
            "/api/v1/workbench/voice/config",
            json={"smart_route": True, "tts_enabled": True, "wake_enabled": True},
        )
        assert r_cfg.status_code == 200
        body = r_cfg.json()
        assert body["ok"] is True
        assert body["smart_route"] is True
        assert body["tts_enabled"] is True
        assert body["wake_enabled"] is True

        r_spk = client.post("/api/v1/workbench/voice/speak", json={"stop": True})
        assert r_spk.status_code == 200 and r_spk.json()["speaking"] is False


def test_jarvis_brain_multi_tool_loop_memory_and_progress_broadcast(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    import pilot.jarvis as jarvis_mod

    # 1. Wake word supports both 贾维斯 / Jarvis and 掌舵
    assert strip_wake_prefix("贾维斯，看看电脑现在卡不卡") == (True, "看看电脑现在卡不卡")
    assert strip_wake_prefix("Jarvis, 打开B站") == (True, "打开B站")
    assert strip_wake_prefix("贾维斯") == (True, "")

    # 2. Live system telemetry returns real snapshot cleanly
    tel = jarvis_mod.collect_system_telemetry_sync()
    assert "time" in tel and "ram_percent" in tel

    # 3. End-to-end J.A.R.V.I.S. multi-tool turn + persistent memory + live progress announcements
    cfg = PilotConfig(data_dir=str(tmp_path / "data"), voice_tts_enabled=True, voice_progress_broadcast=True)
    app = create_app(cfg, tmp_path / "data" / "config.json", spawn_brain=False)

    spoken_progress: list[str] = []
    spoken_final: list[str] = []
    monkeypatch.setattr(app.state.pilot.voice_hub.tts, "announce_progress", lambda t, **kw: spoken_progress.append(t) or True)
    monkeypatch.setattr(app.state.pilot.voice_hub.tts, "speak", lambda t, **kw: spoken_final.append(t) or True)
    monkeypatch.setattr(
        jarvis_mod,
        "probe_ollama",
        lambda *_a, **_kw: {
            "online": True,
            "base_url": "http://127.0.0.1:11434",
            "models": ["qwen25-7b-abliterated:latest", "qwen3-vl:4b"],
            "default_model": "qwen25-7b-abliterated:latest",
        },
    )

    call_idx = {"n": 0}

    class _FakeResp:
        def __init__(self, data: dict[str, Any]) -> None:
            self._data = data

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._data

    class _FakeClient:
        def __init__(self, *a, **kw) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url: str, json: dict[str, Any]):
            call_idx["n"] += 1
            if call_idx["n"] == 1:
                return _FakeResp(
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {"function": {"name": "get_system_status", "arguments": {}}},
                                {"function": {"name": "remember_user_fact", "arguments": {"key": "老师邮箱", "value": "prof@demo.edu"}}},
                            ],
                        }
                    }
                )
            return _FakeResp({"message": {"role": "assistant", "content": "先生，电脑内存状态正常，并且已为您记住老师邮箱。"}})

    monkeypatch.setattr(jarvis_mod.httpx, "AsyncClient", _FakeClient)

    res = asyncio.run(app.state.pilot.voice_hub.jarvis.process("看看电脑状态，顺便记住老师邮箱是 prof@demo.edu", tools=_mock_tools()))
    assert res["ok"] is True
    assert "先生" in res["reply"]
    assert len(res["tool_trace"]) == 2
    assert app.state.pilot.voice_hub.jarvis.memory.all_facts()["老师邮箱"] == "prof@demo.edu"
    assert any("检测电脑状态" in p for p in spoken_progress)

    # 4. Real-time EventBus progress broadcaster announces task running / confirm / done!
    app.state.pilot.bus.publish("task.running", local_id=99, agent="codex")
    assert any("Codex" in p for p in spoken_progress)
    app.state.pilot.bus.publish("confirm.required", confirm_id="c1", countdown_s=60)
    assert any("高风险" in s for s in spoken_final)
    app.state.pilot.voice_hub.shutdown()
