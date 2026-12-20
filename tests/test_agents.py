"""Tests for multi-brain adapters, cold-boot wake bar, Codex sandbox confirm, and live Codex CLI."""

from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from pilot.agents import AgentRouter, discover_claude_bin, discover_codex_bin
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

        # Agents & wake apps list
        ag = client.get("/api/v1/agents").json()
        assert ag["ok"] is True
        ids = {a["id"] for a in ag["agents"]}
        assert {"codex", "antigravity", "claude", "freefall", "dsh", "workbuddy", "doubao"} <= ids

        wk = client.get("/api/v1/wake").json()
        assert wk["ok"] is True
        wids = {w["app_id"] for w in wk["apps"]}
        assert {"antigravity", "chatgpt", "dsh", "workbuddy", "doubao", "ccswitch"} <= wids

        # Mock wake & GUI relay so test does not pop up desktop windows
        pilot.wake.wake = MagicMock(return_value={"ok": True, "app_id": "dsh", "name": "DeepSeek", "action": "focused"})
        pilot.wake.relay_instruction = MagicMock(
            return_value={"ok": True, "app_id": "dsh", "name": "DeepSeek", "clipboard_copied": True, "pasted_and_sent": False, "message": "ok"}
        )

        wr = client.post("/api/v1/wake/dsh")
        assert wr.status_code == 200 and wr.json()["action"] == "focused"

        gr = client.post("/api/v1/tasks", json={"agent": "dsh", "text": "帮我总结这段文字", "auto_send": False})
        assert gr.status_code == 200
        assert gr.json()["task"]["agent"] == "dsh"
        assert gr.json()["task"]["mode"] == "window_relay_copy"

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


@pytest.mark.asyncio
async def test_live_codex_cli_roundtrip_and_resume(tmp_path: Path) -> None:
    """Real end-to-end test against local logged-in ChatGPT Codex CLI (read-only safe prompt)."""
    exe = discover_codex_bin()
    if exe is None:
        pytest.skip("codex.exe not found on this machine")

    cfg = PilotConfig(
        data_dir=str(tmp_path),
        agent_workdir=r"d:\UserData\Documents\GitHub赚钱\freefall-pilot",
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
