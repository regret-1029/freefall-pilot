"""Comprehensive isolated regression tests for v0.5.0 P0/P1/P2 invariants:

- P0: Per-session WS quality isolation, FFP2 binary header & quality_gen tagging,
      lost-wakeup race fix, strict ACK backpressure stall handling,
      server-confirmed agent selection (monotonic selection_version, reject unavailable),
      upfront ASR capability probing.
- P1: Honest availability (Antigravity NEVER hardcoded True; zero-AI Windows PC experience),
      model provenance (`runtime_reported` vs `configured_unconfirmed` vs `app_managed_unknown`),
      HTTP 409 rejection when requesting explicit model on unsupported window-relay tool,
      conservative deterministic voice intent routing (switch / one-shot / quoted-text guard / ambiguous),
      per-host Orca role mappings, launch-only custom tools, desktop relay lock serialization.
- P1/P2: Privacy-safe telemetry histograms (zero prompt/path/token storage) and
         independent Desktop Status Island state/privacy/Lume-follow behavior.
"""

from __future__ import annotations

import asyncio
import io
import json
import struct
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from pilot.config import load_or_create_config
from pilot.island import DesktopIslandController, IslandRect, compute_island_position, sanitize_short_label
from pilot.orca.voice_router import resolve_voice_intent
from pilot.server import create_app
from pilot.win_input import CapturedFrame


def _make_real_jpeg(width: int = 320, height: int = 200, color: tuple[int, int, int] = (30, 120, 220)) -> bytes:
    im = Image.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _real_frame_fn(seq: int, target_hwnd: int | None = None) -> CapturedFrame:
    jpg = _make_real_jpeg(320, 200)
    return CapturedFrame(
        seq=seq,
        ts=time.monotonic(),
        jpeg=jpg,
        width=320,
        height=200,
        display_id=1,
        screen_left=0,
        screen_top=0,
        screen_width=1920,
        screen_height=1080,
        target_hwnd=target_hwnd,
        capture_ms=12.5,
        encode_ms=4.0,
        quality_tier="hd",
    )


def _pair_device(client: TestClient, name: str = "Phone") -> str:
    inv = client.post("/api/v1/invites").json()["invite"]
    resp = client.post("/api/v1/pair", json={"invite": inv, "device_name": name, "client": "android"}).json()
    return resp["token"]


def _unpack_ffp2(raw: bytes) -> tuple[str, int, int, int, int, int, int, bytes]:
    magic, seq, qgen, tcode, flags, enc_ms, cap_ms = struct.unpack("!4sIHBBHH", raw[:16])
    return magic.decode("ascii"), seq, qgen, tcode, flags, enc_ms, cap_ms, raw[16:]


def test_p0_1_per_session_ws_quality_isolation_and_ffp2_header(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19961
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_real_frame_fn)
    pilot = app.state.pilot

    with TestClient(app) as client:
        tok_a = _pair_device(client, "PhoneA")
        tok_b = _pair_device(client, "PhoneB")
        with client.websocket_connect("/api/v1/screen/ws?quality=hd&proto=2", headers={"X-Pilot-Token": tok_a}) as ws_a:
            pkt_a1 = ws_a.receive_bytes()
            magic, _seq, qgen, tcode, _flags, _enc, _cap, jpg = _unpack_ffp2(pkt_a1)
            assert magic == "FFP2" and qgen == 1 and tcode == 3  # 3 == hd
            assert jpg.startswith(b"\xff\xd8")

            # Second device connects at turbo: MUST NOT overwrite Device A's hd tier!
            with client.websocket_connect("/api/v1/screen/ws?quality=turbo&proto=2", headers={"X-Pilot-Token": tok_b}) as ws_b:
                pkt_b1 = ws_b.receive_bytes()
                m_b, _sb, qg_b, tc_b, *_ = _unpack_ffp2(pkt_b1)
                assert m_b == "FFP2" and qg_b == 1 and tc_b == 1  # 1 == turbo

                # Device A ACKs and must STILL receive hd (tier 3), unaffected by Device B!
                ws_a.send_text("a")
                pkt_a2 = ws_a.receive_bytes()
                _, _, qg_a2, tc_a2, *_ = _unpack_ffp2(pkt_a2)
                assert qg_a2 == 1 and tc_a2 == 3

                # Device A switches inline to native with quality_gen=5 (zero reconnect)
                ws_a.send_text("q:native:5")
                pkt_a3 = ws_a.receive_bytes()
                _, _, qg_a3, tc_a3, *_ = _unpack_ffp2(pkt_a3)
                assert qg_a3 == 5 and tc_a3 == 4  # 4 == native

                # Device B MUST STILL be at turbo (tier 1)
                ws_b.send_text("a")
                pkt_b2 = ws_b.receive_bytes()
                _, _, qg_b2, tc_b2, *_ = _unpack_ffp2(pkt_b2)
                assert qg_b2 == 1 and tc_b2 == 1

        assert len(pilot.brain._stream_viewers) == 0


def test_p0_2_lost_wakeup_race_fixed_during_capture(tmp_path: Path) -> None:
    """If request_immediate_frame() fires WHILE a capture is executing, _frame_loop MUST NOT clear and lose it."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.capture_fps = 0.5  # Slow 2s idle interval so a lost wakeup would stall 2 seconds!
    cfg.keep_awake_on_active = False

    capture_times: list[float] = []
    app = create_app(cfg, cfg_path, spawn_brain=False)
    pilot = app.state.pilot

    def _capture_with_mid_wakeup(seq: int, target_hwnd: int | None = None) -> CapturedFrame:
        capture_times.append(time.monotonic())
        if seq == 1:
            # Simulate a user touch input waking capture WHILE frame #1 is still encoding!
            pilot.brain.request_immediate_frame(from_input=True)
        return _real_frame_fn(seq, target_hwnd=target_hwnd)

    pilot.brain._capture_fn = _capture_with_mid_wakeup
    pilot.brain._uses_default_capture = False

    async def _run() -> None:
        pilot.brain._running = True
        loop_task = asyncio.create_task(pilot.brain._frame_loop())
        try:
            deadline = time.monotonic() + 0.8
            while len(capture_times) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
        finally:
            pilot.brain._running = False
            loop_task.cancel()
            try:
                await loop_task
            except asyncio.CancelledError:
                pass

    asyncio.run(_run())
    assert len(capture_times) >= 2, "Second frame was lost/delayed because wakeup.clear() ran after capture!"
    assert (capture_times[1] - capture_times[0]) < 0.6


def test_p0_3_ack_backpressure_stall_never_overruns(tmp_path: Path) -> None:
    """When a client stops ACKing frames, server MUST NOT flood extra frames and MUST record stall + step down."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19967
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_real_frame_fn)
    pilot = app.state.pilot

    with TestClient(app) as client:
        tok = _pair_device(client, "SlowPhone")
        with client.websocket_connect("/api/v1/screen/ws?quality=auto&proto=2", headers={"X-Pilot-Token": tok}) as ws:
            # Receive frame #1 and intentionally DO NOT send ACK!
            first = ws.receive_bytes()
            magic, seq1, *_ = _unpack_ffp2(first)
            assert magic == "FFP2" and seq1 >= 1
            # After 2.0s ACK timeout, server MUST emit a JSON stall notice (NOT another binary frame!)
            stall_txt = ws.receive_text()
            stall_obj = json.loads(stall_txt)
            assert stall_obj["type"] == "stall"
            assert stall_obj["tier"] == "turbo"  # stepped down from smooth -> turbo on congestion!
            assert pilot.telemetry.snapshot()["counters"]["stream_stalls"] >= 1



def test_p0_4_server_confirmed_agent_selection_and_rapid_switches(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.agent_workdir = str(tmp_path)
    cfg.brain_port = 19962
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_real_frame_fn)
    pilot = app.state.pilot
    fake_wake = [
        {"app_id": "antigravity", "name": "Antigravity", "short_label": "Antigravity", "installed": True, "running": False},
        {"app_id": "dsh", "name": "DeepSeek", "short_label": "DeepSeek", "installed": True, "running": False},
        {"app_id": "doubao", "name": "豆包", "short_label": "豆包", "installed": False, "running": False},
        {"app_id": "workbuddy", "name": "WorkBuddy", "short_label": "WorkBuddy", "installed": False, "running": False},
        {"app_id": "chatgpt", "name": "ChatGPT", "short_label": "ChatGPT", "installed": True, "running": False},
    ]
    pilot.wake.list_apps = lambda: fake_wake  # type: ignore[method-assign]

    with patch("pilot.agents.discover_codex_bin", return_value=tmp_path / "codex.exe"):
        (tmp_path / "codex.exe").write_bytes(b"exe")
        with TestClient(app) as client:
            tok = _pair_device(client, "OnePlus")
            hdrs = {"X-Pilot-Token": tok}

            r1 = client.post("/api/v1/session/select-agent", json={"agent": "codex"}, headers=hdrs)
            r2 = client.post("/api/v1/session/select-agent", json={"agent": "dsh"}, headers=hdrs)
            r3 = client.post("/api/v1/session/select-agent", json={"agent": "codex"}, headers=hdrs)
            assert r1.status_code == r2.status_code == r3.status_code == 200
            v1 = r1.json()["selection"]["selection_version"]
            v2 = r2.json()["selection"]["selection_version"]
            v3 = r3.json()["selection"]["selection_version"]
            assert v1 < v2 < v3

            # Switching to uninstalled `doubao` MUST return 409 and preserve `codex`!
            r_bad = client.post("/api/v1/session/select-agent", json={"agent": "doubao"}, headers=hdrs)
            assert r_bad.status_code == 409
            st = client.get("/api/v1/status", headers=hdrs).json()
            assert st["session_selection"]["selected_agent"] == "codex"
            assert st["session_selection"]["selection_version"] == v3
            assert st["session_selection"]["confirmed"] is True


def test_p0_5_and_p1_1_zero_ai_fresh_pc_and_upfront_asr_capabilities(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On a brand-new Windows PC with NO AI installed, Antigravity MUST NOT be fake-online and ASR capability is upfront."""
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)

    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.agent_workdir = ""
    cfg.freefall_dir = str(tmp_path / "nonexistent-freefall")
    cfg.launcher_dir = str(tmp_path / "nonexistent-launcher")
    cfg.brain_port = 19963
    cfg.ollama_url = "http://127.0.0.1:19999"
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_real_frame_fn)
    pilot = app.state.pilot
    pilot.wake.list_apps = lambda: [  # type: ignore[method-assign]
        {"app_id": aid, "name": aid, "short_label": aid, "installed": False, "running": False}
        for aid in ("antigravity", "gemini", "chatgpt", "dsh", "workbuddy", "doubao", "ccswitch", "ollama")
    ]
    pilot.asr.available = lambda: False  # type: ignore[method-assign]

    with (
        patch("pilot.agents.discover_codex_bin", return_value=None),
        patch("pilot.agents.discover_agy_bin", return_value=None),
    ):
        with TestClient(app) as client:
            tok = _pair_device(client, "FreshPhone")
            hdrs = {"X-Pilot-Token": tok}
            st = client.get("/api/v1/status", headers=hdrs).json()

            # ZERO fake-online AI tools (Antigravity is honestly available=False!)
            agents = {a["id"]: a for a in st["agents"]}
            assert agents["antigravity"]["available"] is False
            assert agents["antigravity"]["status"] == "not_installed"
            assert all(not a["available"] for a in st["agents"])
            assert st["session_selection"]["selected_agent"] == ""
            assert st["session_selection"]["target_available"] is False

            # Upfront ASR capability probe tells phone BEFORE recording that PC offline ASR is absent
            assert st["asr_capabilities"]["pc_asr_ready"] is False
            assert st["asr_capabilities"]["preferred_mode"] == "phone_system"

            # Tools endpoint confirms has_any_ai == False
            tools_res = client.get("/api/v1/tools", headers=hdrs).json()
            assert tools_res["has_any_ai"] is False

            # Flipping PC offline ASR ready updates status cleanly
            pilot.asr.available = lambda: True  # type: ignore[method-assign]
            st2 = client.get("/api/v1/status", headers=hdrs).json()
            assert st2["asr_capabilities"]["pc_asr_ready"] is True
            assert st2["asr_capabilities"]["preferred_mode"] == "pc_offline"


def test_p1_2_model_provenance_and_409_when_model_unsupported(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.agent_workdir = str(tmp_path)
    cfg.brain_port = 19964
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_real_frame_fn)
    pilot = app.state.pilot
    pilot.wake.list_apps = lambda: [  # type: ignore[method-assign]
        {"app_id": "doubao", "name": "豆包", "short_label": "豆包", "installed": True, "running": True},
        {"app_id": "chatgpt", "name": "ChatGPT", "short_label": "ChatGPT", "installed": True, "running": False},
    ]

    with patch("pilot.agents.discover_codex_bin", return_value=tmp_path / "codex.exe"):
        (tmp_path / "codex.exe").write_bytes(b"exe")
        with TestClient(app) as client:
            tok = _pair_device(client)
            hdrs = {"X-Pilot-Token": tok}

            # 1. Requesting an explicit model on window-relay `doubao` MUST return HTTP 409 (never silently ignore!)
            r_blk = client.post(
                "/api/v1/tasks",
                json={"agent": "doubao", "text": "润色这段文字", "requested_model": "gpt-5.4"},
                headers=hdrs,
            )
            assert r_blk.status_code == 409
            assert "不支持指定模型" in r_blk.json()["detail"]

            # 2. Selecting `doubao` with explicit requested_model also fails cleanly with 409
            r_sel = client.post(
                "/api/v1/session/select-agent",
                json={"agent": "doubao", "requested_model": "gpt-5.4"},
                headers=hdrs,
            )
            assert r_sel.status_code == 409
            assert r_sel.json()["code"] == "model_selection_unsupported"

            # 3. Model provenance distinguishes app_managed_unknown vs runtime_reported
            st1 = client.get("/api/v1/status", headers=hdrs).json()
            by_id = {a["id"]: a for a in st1["agents"]}
            assert by_id["doubao"]["model_source"] == "app_managed_unknown"
            assert "桌面应用" in by_id["doubao"]["model_label"]

            pilot.orca.record_runtime_model("codex", "gpt-5.4-codex")
            st2 = client.get("/api/v1/status", headers=hdrs).json()
            by_id2 = {a["id"]: a for a in st2["agents"]}
            assert by_id2["codex"]["model_source"] == "runtime_reported"
            assert by_id2["codex"]["model_name"] == "gpt-5.4-codex"
            assert "本次使用 gpt-5.4-codex" in by_id2["codex"]["model_label"]


def test_p1_3_conservative_voice_intent_router() -> None:
    tools = [
        {"id": "codex", "name": "GPT / Codex", "short_name": "Codex", "aliases": ["codex", "gpt"]},
        {"id": "gemini", "name": "Gemini（桌面端）", "short_name": "Gemini", "aliases": ["gemini", "谷歌"]},
        {"id": "doubao", "name": "豆包", "short_name": "豆包", "aliases": ["豆包", "doubao"]},
        {"id": "dsh", "name": "DeepSeek", "short_name": "DeepSeek", "aliases": ["deepseek", "dsh"]},
    ]
    roles = {"coding": "codex", "writing": "doubao", "analysis": "dsh"}

    # 1. Pure switch -> no task created
    sw = resolve_voice_intent("切换到 Codex。", tools, roles)
    assert sw["kind"] == "switch_agent" and sw["target_agent"] == "codex"
    assert sw["creates_task"] is False and sw["changes_default"] is True

    sw_gem = resolve_voice_intent("切换到 Gemini", tools, roles)
    assert sw_gem["kind"] == "switch_agent" and sw_gem["target_agent"] == "gemini"
    one_gem = resolve_voice_intent("让 Gemini 帮我总结这段文字", tools, roles)
    assert one_gem["kind"] == "oneshot_delegate" and one_gem["target_agent"] == "gemini" and one_gem["payload"] == "总结这段文字"

    # 2. One-shot delegation -> keeps default untouched
    one = resolve_voice_intent("让豆包帮我润色这段文字", tools, roles)
    assert one["kind"] == "oneshot_delegate" and one["target_agent"] == "doubao"
    assert one["payload"] == "润色这段文字" and one["changes_default"] is False

    # 3. Quoted / meta-editing guard -> MUST stay normal text (ZERO false trigger!)
    quoted = resolve_voice_intent("把文中的‘切到豆包’改成‘打开豆包’", tools, roles)
    assert quoted["kind"] == "normal" and quoted["target_agent"] is None

    # 4. Direct PC command prefix
    pc = resolve_voice_intent("控电脑，打开记事本", tools, roles)
    assert pc["kind"] == "pc_command" and pc["payload"] == "打开记事本"

    # 5. Stop / takeover
    st = resolve_voice_intent("暂停，我自己来操作。", tools, roles)
    assert st["kind"] == "stop_takeover" and st["creates_task"] is False

    # 6. Explicit model request
    mod = resolve_voice_intent("用模型 gpt-5.4 审查这次修改", tools, roles)
    assert mod["kind"] == "model_request" and mod["requested_model"] == "gpt-5.4" and mod["payload"] == "审查这次修改"

    # 7. Role alias shortcut ("切到文案助手")
    rsw = resolve_voice_intent("切到文案助手", tools, roles)
    assert rsw["kind"] == "switch_agent" and rsw["target_agent"] == "doubao"

    # 8. Ambiguous duplicate alias returns candidates instead of guessing
    dup_tools = tools + [{"id": "custom_ds", "name": "DeepSeek Web", "short_name": "DS Web", "aliases": ["deepseek"]}]
    amb = resolve_voice_intent("切换到 DeepSeek", dup_tools, roles)
    assert amb["kind"] == "ambiguous" and len(amb["candidates"]) == 2


def test_p1_4_orca_roles_custom_launch_only_and_desktop_serialization(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.agent_workdir = str(tmp_path)
    cfg.brain_port = 19965
    cfg.keep_awake_on_active = False

    fake_exe = tmp_path / "MyCustomAI.exe"
    fake_exe.write_bytes(b"MZ")

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_real_frame_fn)
    pilot = app.state.pilot
    pilot.wake.list_apps = lambda: [  # type: ignore[method-assign]
        {"app_id": "dsh", "name": "DeepSeek", "short_label": "DeepSeek", "installed": True, "running": True},
        {"app_id": "doubao", "name": "豆包", "short_label": "豆包", "installed": True, "running": True},
    ]

    with TestClient(app) as client:
        # 1. Register custom launch-only tool locally -> strictly honest `installed_launch_only`, `available=False`
        r_add = client.post("/api/v1/tools/custom", json={"name": "Cursor", "exe_path": str(fake_exe)})
        assert r_add.status_code == 200
        tools = {t["id"]: t for t in r_add.json()["tools"]}
        assert tools["cursor"]["status"] == "installed_launch_only"
        assert tools["cursor"]["available"] is False
        assert tools["cursor"]["capabilities"]["can_launch"] is True
        assert tools["cursor"]["capabilities"]["can_send"] is False

        # 2. Persist Orca role assignment per host
        r_roles = client.post("/api/v1/roles", json={"roles": {"writing": "dsh"}})
        assert r_roles.status_code == 200
        rmap = {r["id"]: r["agent_id"] for r in r_roles.json()["roles"]}
        assert rmap["writing"] == "dsh"
        assert (tmp_path / "orca_tools.json").exists()

    # 3. Concurrent GUI relay dispatches MUST serialize cleanly via `_desktop_input_lock`
    # (use a fresh app instance since exiting TestClient lifespan trips StopGate on shutdown)
    app2 = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_real_frame_fn)
    pilot2 = app2.state.pilot
    active_inside = 0
    max_concurrent = 0

    def _slow_relay(app_id: str, text: str, auto_send: bool = True, generation: int = 0) -> dict:
        nonlocal active_inside, max_concurrent
        active_inside += 1
        max_concurrent = max(max_concurrent, active_inside)
        time.sleep(0.06)
        active_inside -= 1
        return {"ok": True, "pasted": True, "pasted_and_sent": True, "clipboard_copied": True, "message": "ok"}

    pilot2.wake.relay_instruction = _slow_relay  # type: ignore[method-assign]

    async def _run_parallel() -> None:
        await asyncio.gather(
            pilot2.agents.submit("dsh", "任务1"),
            pilot2.agents.submit("doubao", "任务2"),
        )

    asyncio.run(_run_parallel())
    pilot2.ledger.close()
    assert max_concurrent == 1, f"GUI relay tasks overlapped concurrently ({max_concurrent})!"


def test_p1_5_and_p2_1_telemetry_privacy_and_desktop_island(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19966
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_real_frame_fn)
    with TestClient(app) as client:
        tok = _pair_device(client)
        hdrs = {"X-Pilot-Token": tok}

        # Telemetry accepts numeric timings and ignores/strips arbitrary sensitive fields
        client.post(
            "/api/v1/diagnostics/client",
            json={
                "metrics": {"switch_confirm_ms": 42.5, "voice_stop_ms": 18.0},
                "counters": {"stream_stalls": 1},
            },
            headers=hdrs,
        )
        diag = client.get("/api/v1/diagnostics", headers=hdrs).json()
        assert diag["ok"] is True
        assert diag["telemetry"]["metrics"]["switch_confirm_ms"]["p50_ms"] == 42.5
        assert diag["telemetry"]["counters"]["stream_stalls"] == 1
        # Verify privacy notice present
        assert "不保存语音" in diag["telemetry"]["privacy_notice"]

        # Desktop Island config & state API
        r_isl = client.post("/api/v1/island/config", json={"enabled": True, "follow_lume": True}, headers=hdrs)
        assert r_isl.status_code == 200 and r_isl.json()["island"]["enabled"] is True

    # Island state privacy & Lume follow layout math
    assert sanitize_short_label("C:\\Users\\secret\\key.txt") == ""
    assert sanitize_short_label("sk-1234567890abcdef") == ""
    assert sanitize_short_label("Codex") == "Codex"

    isl = DesktopIslandController(enabled=True, follow_lume=True)
    isl.on_event("voice.state", {"state": "listening", "text": "机密语音内容绝不能出现"})
    snap = isl.snapshot()
    assert snap["visible"] is True and snap["phase"] == "listening"
    assert "机密" not in json.dumps(snap, ensure_ascii=False)

    isl.on_event("estop.tripped", {})
    assert isl.snapshot()["phase"] == "estop"

    # Lume layout follow vs standalone fallback when Lume closes
    x_f, y_f, mode_f = compute_island_position(
        screen_w=2560,
        pill_w=220,
        lume_rect=IslandRect(1100, 10, 1460, 56),
        follow_lume=True,
    )
    assert mode_f == "lume_follow" and y_f == 64 and x_f == 1170
    x_s, y_s, mode_s = compute_island_position(
        screen_w=2560,
        pill_w=220,
        lume_rect=None,
        follow_lume=True,
    )
    assert mode_s == "bezel_notch" and y_s == 0 and x_s == (2560 - 220) // 2
    x_p, y_p, mode_p = compute_island_position(
        screen_w=2560,
        pill_w=220,
        lume_rect=None,
        follow_lume=True,
        style="pill",
    )
    assert mode_p == "standalone_top" and y_p == 12 and x_p == (2560 - 220) // 2

    # Real EventBus event names from router.emergency_stop_all (`stop.result`) & routes_tasks.resume (`control.resumed`)
    isl.on_event("stop.result", {"stop_status": "partial"})
    s_part = isl.snapshot()
    assert s_part["phase"] == "estop" and "核查" in s_part["subtitle"]
    isl.on_event("control.resumed", {"ok": True})
    assert isl.snapshot()["phase"] == "idle"


def test_v051_audit_task_uses_session_selection_and_zero_ai_409(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """POST /api/v1/tasks without explicit `agent` MUST follow server-confirmed session_selection (and 409 on zero-AI PC)."""
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)

    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.agent_workdir = str(tmp_path)
    cfg.freefall_dir = str(tmp_path / "no-ff")
    cfg.brain_port = 19968
    cfg.ollama_url = "http://127.0.0.1:19999"
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_real_frame_fn)
    pilot = app.state.pilot
    pilot.wake.list_apps = lambda: [  # type: ignore[method-assign]
        {"app_id": "dsh", "name": "DeepSeek", "short_label": "DeepSeek", "installed": True, "running": True},
        {"app_id": "doubao", "name": "豆包", "short_label": "豆包", "installed": True, "running": True},
    ]
    pilot.wake.relay_instruction = lambda app_id, text, auto_send=True, generation=0: {  # type: ignore[method-assign]
        "ok": True,
        "pasted": True,
        "pasted_and_sent": True,
        "clipboard_copied": True,
        "message": f"sent to {app_id}",
    }

    with TestClient(app) as client:
        tok = _pair_device(client, "AuditPhone")
        hdrs = {"X-Pilot-Token": tok}

        # Confirm session selection = doubao -> omitting `agent` in /api/v1/tasks MUST route to doubao (NOT cfg.default_agent codex!)
        r_sel = client.post("/api/v1/session/select-agent", json={"agent": "doubao"}, headers=hdrs)
        assert r_sel.status_code == 200
        r_task = client.post("/api/v1/tasks", json={"text": "帮我改短这段话"}, headers=hdrs)
        assert r_task.status_code == 200
        assert r_task.json()["task"]["agent"] == "doubao"

        # When zero AI tools are installed/available, omitting `agent` returns clean HTTP 409 instead of crashing into codex
        pilot.wake.list_apps = lambda: [  # type: ignore[method-assign]
            {"app_id": aid, "name": aid, "short_label": aid, "installed": False, "running": False}
            for aid in ("antigravity", "chatgpt", "dsh", "workbuddy", "doubao")
        ]
        with (
            patch("pilot.agents.discover_codex_bin", return_value=None),
            patch("pilot.agents.discover_agy_bin", return_value=None),
        ):
            tok2 = _pair_device(client, "ZeroAiPhone")
            client.post("/api/v1/tools/probe", headers={"X-Pilot-Token": tok2})
            r_zero = client.post("/api/v1/tasks", json={"text": "你好"}, headers={"X-Pilot-Token": tok2})
            assert r_zero.status_code == 409
            assert "未接入可用 AI" in r_zero.json()["detail"]

            # Live E-Stop + Resume must drive Desktop Island state directly through EventBus!
            pilot.configure_island(enabled=True)
            client.post("/api/v1/stop", headers={"X-Pilot-Token": tok2})
            assert pilot.island_snapshot()["phase"] == "estop"
            client.post("/api/v1/resume", headers={"X-Pilot-Token": tok2})
            assert pilot.island_snapshot()["phase"] == "idle"
