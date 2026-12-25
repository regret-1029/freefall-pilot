"""Tests for multi-brain adapters, cold-boot wake bar, Codex sandbox confirm, and live Codex CLI."""

from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from pilot.agents import AgentRouter, discover_codex_bin
from pilot.brain_client import BrainSupervisor, EventBus
from pilot.config import PilotConfig, load_or_create_config
from pilot.ledger import Ledger
from pilot.power import PowerKeepAwake
from pilot.server import create_app
from pilot.wake import WakeManager
from pilot.win_input import CapturedFrame


def _dummy_frame(seq: int) -> CapturedFrame:
    im = Image.new("RGB", (320, 200), color=(20, 30, 40))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=60)
    return CapturedFrame(seq, time.monotonic(), buf.getvalue(), 320, 200, 1, 0, 0, 1920, 1080)


def test_multi_brain_api_wake_and_codex_sandbox_confirm(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    with TestClient(app) as client:
        pilot = app.state.pilot
        # Pair device & set PIN
        client.post("/api/v1/pin", json={"pin": "4321"})
        code = client.post("/api/v1/invites").json()["invite"]
        assert client.post("/api/v1/pair", json={"invite": code, "device_name": "Phone"}).status_code == 200

        # Agents & wake apps list: 8 supported agents (incl. Gemini Desktop & local Ollama), NO Claude Code
        ag = client.get("/api/v1/agents").json()
        assert ag["ok"] is True
        ids = {a["id"] for a in ag["agents"]}
        assert ids == {"codex", "antigravity", "gemini", "dsh", "workbuddy", "doubao", "ollama", "freefall"}
        assert "claude" not in ids
        assert all(a.get("role_desc") for a in ag["agents"])

        wk = client.get("/api/v1/wake").json()
        assert wk["ok"] is True
        wids = {w["app_id"] for w in wk["apps"]}
        assert {"antigravity", "gemini", "chatgpt", "dsh", "workbuddy", "doubao", "ccswitch", "ollama"} <= wids
        assert "claude" not in wids

        # Mock wake so test does not pop up desktop windows
        pilot.wake.wake = MagicMock(return_value={"ok": True, "app_id": "dsh", "name": "DeepSeek", "action": "focused"})

        wr = client.post("/api/v1/wake/dsh")
        assert wr.status_code == 200 and wr.json()["action"] == "focused"

        # Rejected unknown/removed agent (claude) cleanly returns 400
        gr = client.post("/api/v1/tasks", json={"agent": "claude", "text": "test"})
        assert gr.status_code == 400

        # Foreground-verified GUI relay (dsh) routes safely through wake.relay_instruction
        pilot.wake.relay_instruction = MagicMock(return_value={
            "ok": True,
            "app_id": "dsh",
            "name": "DeepSeek Harness (DSH)",
            "foreground_verified": True,
            "pasted_and_sent": True,
            "message": "已核对前台为「DeepSeek Harness (DSH)」并发送指令",
        })
        dsh_res = client.post("/api/v1/tasks", json={"agent": "dsh", "text": "写一段总结", "auto_send": True})
        assert dsh_res.status_code == 200
        assert dsh_res.json()["task"]["state"] == "done"
        assert dsh_res.json()["task"]["outcome"] == "sent_unconfirmed"
        pilot.wake.relay_instruction.assert_called_once()
        call_args, call_kwargs = pilot.wake.relay_instruction.call_args
        assert call_args == ("dsh", "写一段总结")
        assert call_kwargs["auto_send"] is True
        assert isinstance(call_kwargs["generation"], int)

        # Codex sandbox upgrade requires 409 + PIN; blocked on public tunnel
        pilot.cfg.public_tunnel_mode = True
        assert client.post("/api/v1/codex/sandbox", json={"sandbox": "danger-full-access"}).status_code == 403
        pilot.cfg.public_tunnel_mode = False

        cs = client.post("/api/v1/codex/sandbox", json={"sandbox": "danger-full-access"})
        assert cs.status_code == 409
        cid = cs.json()["confirm_id"]
        assert client.post(f"/api/v1/confirm/{cid}", json={"approved": True, "pin": "0000"}).status_code == 403
        ok_sb = client.post(f"/api/v1/confirm/{cid}", json={"approved": True, "pin": "4321"})
        assert ok_sb.status_code == 200 and ok_sb.json()["sandbox"] == "danger-full-access"

        # Emergency stop drops codex_sandbox back to workspace-write
        es = client.post("/api/v1/stop")
        assert es.status_code == 200 and es.json()["codex_sandbox"] == "workspace-write"


def test_relay_instruction_hard_foreground_safety_gate(tmp_path: Path) -> None:
    """Verify GUI relay NEVER pastes/sends into WeChat or a browser tab with matching title."""
    injector = MagicMock()
    wm = WakeManager(tmp_path, injector=injector)
    wm.wake = MagicMock(return_value={"ok": True, "app_id": "doubao", "name": "豆包", "action": "focused"})

    # Case 1: Foreground is WeChat (even if chat window title contains "豆包"!)
    with (
        patch("pilot.wake.focus_window_by_keywords", return_value=(False, "")),
        patch("pilot.wake.get_foreground_window_info", return_value=(1234, "豆包 - 微信", "weixin.exe")),
        patch("pilot.wake.set_clipboard_text", return_value=True),
        patch("pilot.wake.time.sleep", return_value=None),
        patch("pilot.wake._monotonic", side_effect=[0.0, 0.1, 5.0]),
    ):
        res = wm.relay_instruction("doubao", "帮我写周报", auto_send=True)
        assert res["ok"] is False
        assert res["foreground_verified"] is False
        assert res["pasted_and_sent"] is False
        assert "防误发已拦截" in res["message"]
        injector.press_combo.assert_not_called()

    # Case 2: Foreground is Chrome tab mentioning DeepSeek — must ALSO block!
    wm.wake = MagicMock(return_value={"ok": True, "app_id": "dsh", "name": "DeepSeek", "action": "focused"})
    with (
        patch("pilot.wake.focus_window_by_keywords", return_value=(False, "")),
        patch("pilot.wake.get_foreground_window_info", return_value=(2222, "DeepSeek - Google Chrome", "chrome.exe")),
        patch("pilot.wake.set_clipboard_text", return_value=True),
        patch("pilot.wake.time.sleep", return_value=None),
        patch("pilot.wake._monotonic", side_effect=[0.0, 0.1, 5.0]),
    ):
        res2 = wm.relay_instruction("dsh", "帮我查资料", auto_send=True)
        assert res2["ok"] is False
        injector.press_combo.assert_not_called()

    # Case 3: Foreground genuinely matches Doubao app — allows Ctrl+V then Enter
    wm.wake = MagicMock(return_value={"ok": True, "app_id": "doubao", "name": "豆包", "action": "focused"})
    with (
        patch("pilot.wake.focus_window_by_keywords", return_value=(True, "豆包")),
        patch("pilot.wake.get_foreground_window_info", return_value=(3333, "豆包", "doubao.exe")),
        patch("pilot.wake.set_clipboard_text", return_value=True),
        patch("pilot.wake.time.sleep", return_value=None),
        patch("pilot.wake._monotonic", side_effect=[0.0, 0.1, 0.2]),
    ):
        res3 = wm.relay_instruction("doubao", "你好豆包", auto_send=True)
        assert res3["ok"] is True
        assert res3["foreground_verified"] is True
        assert res3["pasted_and_sent"] is True
        assert injector.press_combo.call_count == 2
        assert injector.press_combo.call_args_list[0].args == (["ctrl", "v"],)
        assert injector.press_combo.call_args_list[1].args == (["return"],)


@pytest.mark.asyncio
async def test_live_codex_cli_roundtrip_and_resume(tmp_path: Path) -> None:
    """Real end-to-end test against local logged-in ChatGPT Codex CLI (read-only safe prompt)."""
    exe = discover_codex_bin()
    if exe is None:
        pytest.skip("codex.exe not found on this machine")

    cfg = PilotConfig(
        data_dir=str(tmp_path),
        agent_workdir=str(Path(__file__).resolve().parent.parent),
        codex_sandbox="read-only",
        keep_awake_on_active=False,
    )
    ledger = Ledger(cfg.db_path())
    bus = EventBus()
    power = PowerKeepAwake(enabled=False)
    brain = BrainSupervisor(cfg, ledger, bus, power=power, capture_fn=_dummy_frame, spawn_brain=False)
    wake = WakeManager(Path(cfg.launcher_dir))
    router = AgentRouter(cfg, ledger, bus, brain, wake, power)
    router.codex_sandbox = "read-only"

    try:
        t1 = await router.submit(
            "codex",
            "Reply with exactly the token PILOT_ROUND1 and do not run any tools.",
            attach_screenshot=False,
            actor="pytest",
        )
        deadline = time.monotonic() + 45.0
        final1 = None
        while time.monotonic() < deadline:
            cur = ledger.get_task(t1["local_id"])
            if cur and cur["state"] in ("done", "failed", "stopped"):
                final1 = cur
                break
            await asyncio.sleep(0.3)

        assert final1 is not None, "Codex task timed out"
        reply_low = (final1.get("reply") or "").lower()
        if final1["state"] == "failed" and ("usage limit" in reply_low or "not logged in" in reply_low):
            pytest.skip(f"ChatGPT Codex unavailable right now: {final1['reply']}")
        assert final1["state"] == "done", f"Codex failed: {final1}"
        assert "PILOT_ROUND1" in (final1["reply"] or "")
        assert final1["session_id"], "Expected Codex thread_id saved in session_id"

        # Verify multi-turn resume on the exact same Codex thread
        t2 = await router.reply_task(
            final1["local_id"],
            "Now reply with exactly the token PILOT_ROUND2 and do not run any tools.",
            actor="pytest",
        )
        assert t2["parent_local_id"] == final1["local_id"]
        deadline = time.monotonic() + 45.0
        final2 = None
        while time.monotonic() < deadline:
            cur = ledger.get_task(t2["local_id"])
            if cur and cur["state"] in ("done", "failed", "stopped"):
                final2 = cur
                break
            await asyncio.sleep(0.3)

        assert final2 is not None and final2["state"] == "done", f"Codex resume failed: {final2}"
        assert "PILOT_ROUND2" in (final2["reply"] or "")
        print(f"\n[LIVE CODEX] thread={final1['session_id']} round1={final1['reply']!r} round2={final2['reply']!r}")
    finally:
        await router.emergency_stop_all(actor="pytest-cleanup")
        ledger.close()
