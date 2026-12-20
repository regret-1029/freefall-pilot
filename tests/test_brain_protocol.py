"""Real integration tests against local Freefall Brain v0.3.0 AND confirm.request/reply protocol."""

from __future__ import annotations

import asyncio
import io
import json
import statistics
import time
from pathlib import Path

import pytest
import websockets
from PIL import Image

from pilot.brain_client import BrainSupervisor, EventBus
from pilot.config import PilotConfig
from pilot.ledger import Ledger
from pilot.win_input import CapturedFrame


def _dummy_frame(seq: int) -> CapturedFrame:
    im = Image.new("RGB", (640, 400), color=(240, 240, 240))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=60)
    return CapturedFrame(
        seq=seq,
        ts=time.monotonic(),
        jpeg=buf.getvalue(),
        width=640,
        height=400,
        display_id=1,
        screen_left=0,
        screen_top=0,
        screen_width=1280,
        screen_height=800,
    )


@pytest.mark.asyncio
async def test_real_freefall_brain_handshake_task_and_20_estops(tmp_path: Path) -> None:
    """Spawns the ACTUAL installed freefall-brain with fake:demo, verifies HMAC owner
    handshake, real task execution, control-channel reconciliation, and 20/20 emergency stops.
    """
    cfg = PilotConfig(
        data_dir=str(tmp_path),
        brain_port=18769,
        default_mode="dry-run",
        provider_override="fake:demo",
        decider_override="local",
        capture_fps=2.0,
        keep_awake_on_active=False,
    )
    if not cfg.freefall_python().exists():
        pytest.skip("Local Freefall installation not found")

    ledger = Ledger(cfg.db_path())
    bus = EventBus()
    sup = BrainSupervisor(cfg, ledger, bus, capture_fn=_dummy_frame, spawn_brain=True)

    await sup.start()
    try:
        connected = await sup.wait_connected(timeout=20.0)
        assert connected is True, f"Brain failed to connect: {sup.last_error}"
        assert sup.brain_session_id
        assert sup.mode == "dry-run"
        assert sup.drive_consent is False

        # Submit a real task using fake:demo in dry-run
        task = await sup.submit_task("scroll down and check screen", mode="dry-run", actor="pytest")
        assert task["freefall_id"] is not None

        # Wait up to 15s for task completion via real WS events
        deadline = time.monotonic() + 15.0
        final = None
        while time.monotonic() < deadline:
            cur = ledger.get_task(task["local_id"])
            if cur and cur["state"] in ("done", "stopped", "failed"):
                final = cur
                break
            await asyncio.sleep(0.2)

        assert final is not None, "Task did not finish in time"
        assert final["state"] in ("done", "stopped")

        # Reconcile with brain control channel: active_diff must be 0
        rec = await sup.reconcile_now()
        assert rec["active_diff"] == 0

        # 20/20 emergency stop stress test (explicitly resuming after each E-Stop)
        latencies_ms: list[int] = []
        for i in range(20):
            if i > 0:
                await sup.resume(actor=f"pytest-resume-{i}")
            if i % 4 == 0:
                # Start an instant/planned task right before stopping
                try:
                    await sup.submit_task("scroll down", mode="dry-run", actor="pytest-estop")
                except Exception:
                    pass
            res = await sup.emergency_stop(actor=f"pytest-{i}")
            assert res["ok"] is True
            latencies_ms.append(res["elapsed_ms"])
            assert res["mode"] == "dry-run"
            assert sup.drive_consent is False

        assert len(latencies_ms) == 20
        p50 = statistics.median(latencies_ms)
        p95 = sorted(latencies_ms)[18]
        print(f"\n[E-STOP 20/20] p50={p50}ms p95={p95}ms max={max(latencies_ms)}ms")
        assert max(latencies_ms) < 2500
    finally:
        await sup.stop()
        ledger.close()


@pytest.mark.asyncio
async def test_confirm_request_reply_and_estop_cancellation(tmp_path: Path) -> None:
    """Verifies real WS confirm.request -> ledger -> phone reply -> confirm.reply round-trip,
    plus emergency_stop cancelling pending confirms with approved=False.
    """
    received_replies: list[dict] = []
    received_nacks: list[dict] = []

    async def fake_brain_handler(ws):
        raw = await ws.recv()
        create = json.loads(raw)
        assert create["type"] == "session.create"
        await ws.send(json.dumps({
            "type": "session.created",
            "data": {"session": "s_test", "provider": "fake:demo", "decider": "local"},
        }))
        # Wait briefly for first frame, then send confirm.request #1 (to be approved)
        await asyncio.sleep(0.15)
        await ws.send(json.dumps({
            "type": "confirm.request",
            "data": {"confirm_id": "cfm_ok", "cmd_id": "c_1", "summary": 'click 100 200 (button "Send")', "countdown_s": 60},
        }))
        # Also send confirm.request #2 (to be cancelled by emergency_stop)
        await ws.send(json.dumps({
            "type": "confirm.request",
            "data": {"confirm_id": "cfm_cancel", "cmd_id": "c_2", "summary": 'press delete (Delete file)', "countdown_s": 60},
        }))
        async for msg in ws:
            if isinstance(msg, str):
                ev = json.loads(msg)
                if ev.get("type") == "confirm.reply":
                    received_replies.append(ev["data"])
                elif ev.get("type") == "computer.input.nack":
                    received_nacks.append(ev["data"])

    async with websockets.serve(fake_brain_handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        cfg = PilotConfig(data_dir=str(tmp_path), brain_port=port, capture_fps=2.0, keep_awake_on_active=False)
        ledger = Ledger(cfg.db_path())
        bus = EventBus()
        notifications: list[tuple[str, str, dict]] = []

        async def _capture_notify(t: str, m: str, meta: dict) -> None:
            notifications.append((t, m, meta))

        sup = BrainSupervisor(
            cfg, ledger, bus, capture_fn=_dummy_frame, notify_callback=_capture_notify, spawn_brain=False
        )
        await sup.start()
        try:
            assert await sup.wait_connected(timeout=5.0) is True
            # Wait until both confirms arrive in ledger
            deadline = time.monotonic() + 5.0
            while len(ledger.list_pending_confirms()) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.05)

            pending = ledger.list_pending_confirms()
            assert {c["confirm_id"] for c in pending} == {"cfm_ok", "cfm_cancel"}
            assert any(meta.get("kind") == "confirm" for _, _, meta in notifications)

            # Approve cfm_ok from phone
            await sup.reply_freefall_confirm("cfm_ok", True, actor="device:phone")
            # Emergency stop must cancel remaining cfm_cancel with approved=False
            await sup.emergency_stop(actor="device:phone")
            await asyncio.sleep(0.15)

            by_id = {r["confirm_id"]: r["approved"] for r in received_replies}
            assert by_id.get("cfm_ok") is True
            assert by_id.get("cfm_cancel") is False
            assert len(received_nacks) >= 1
            assert ledger.get_confirm("cfm_ok")["status"] == "approved"  # type: ignore[index]
            assert ledger.get_confirm("cfm_cancel")["status"] == "cancelled"  # type: ignore[index]
        finally:
            await sup.stop()
            ledger.close()
