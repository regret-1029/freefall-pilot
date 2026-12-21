"""Deterministic reproduction & regression tests for the 5 v0.4.3 hardening fixes."""

from __future__ import annotations

import asyncio
import io
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from pilot.config import load_or_create_config
from pilot.server import create_app
from pilot.win_input import CapturedFrame


def _rgb_frame(seq: int, rgb: tuple[int, int, int], *, target_hwnd: int | None = None) -> CapturedFrame:
    im = Image.new("RGB", (64, 48), color=rgb)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return CapturedFrame(
        seq=seq,
        ts=time.monotonic(),
        jpeg=buf.getvalue(),
        width=64,
        height=48,
        display_id=1,
        screen_left=0,
        screen_top=0,
        screen_width=640,
        screen_height=480,
        target_hwnd=target_hwnd,
    )


def _pair(client: TestClient) -> None:
    code = client.post("/api/v1/invites").json()["invite"]
    assert client.post("/api/v1/pair", json={"invite": code, "device_name": "Phone"}).status_code == 200


def test_v043_1_acknowledge_stale_task_restores_confirmed_estop(tmp_path: Path) -> None:
    """Fix #1: Unacknowledged stale_unknown keeps E-Stop partial (503); acknowledging restores confirmed (200)."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19971
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _rgb_frame(s, (10, 10, 10)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)

        t = pilot.ledger.create_task("远端任务", agent="antigravity", session_id="c1", mode="原生直连", state="active")
        # 1st E-Stop marks Antigravity task stale_unknown and returns HTTP 503 partial
        r1 = client.post("/api/v1/stop")
        assert r1.status_code == 503 and r1.json()["stop_status"] == "partial"
        assert pilot.ledger.get_task(t["local_id"])["state"] == "stale_unknown"

        # User verifies PC and acknowledges the stale task
        ack = client.post(f"/api/v1/tasks/{t['local_id']}/acknowledge", json={"resolution": "verified"})
        assert ack.status_code == 200, f"Expected 200 acknowledge, got {ack.status_code}: {ack.text}"
        t_after = pilot.ledger.get_task(t["local_id"])
        assert t_after["state"] == "done" and t_after["outcome"] == "acknowledged"
        assert t_after["stale_reason"] is None

        # Subsequent E-Stop with no active/stale tasks cleanly returns HTTP 200 confirmed!
        r2 = client.post("/api/v1/stop")
        assert r2.status_code == 200 and r2.json()["stop_status"] == "confirmed"


def test_v043_3_screenshot_retry_dedup_and_preserve_on_locked_failure(tmp_path: Path) -> None:
    """Fix #3: Retrying same request_id + attachment token deduplicates cleanly; 423 locked does NOT burn staged frame."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19972
    cfg.keep_awake_on_active = False
    wd = tmp_path / "ws"
    wd.mkdir()
    cfg.agent_workdir = str(wd)

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _rgb_frame(s, (200, 10, 10)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)
        codex_calls = 0

        async def fake_codex(local_id: int, cmd: list[str], img_tmp: Path | None, generation: int | None = None) -> None:
            nonlocal codex_calls
            codex_calls += 1
            pilot.ledger.update_task(local_id, state="done", outcome="completed", reply="ok")
            if img_tmp and img_tmp.exists():
                img_tmp.unlink(missing_ok=True)

        pilot.agents._run_codex_proc = fake_codex  # type: ignore[method-assign]

        # Stage preview frame
        st = client.post("/api/v1/attachments/frame").json()
        tok, seq = st["frame_token"], st["frame_seq"]

        # 1) Submit while E-Stop locked -> 423 Locked, AND staged frame must STILL exist after resume!
        pilot.stop_gate.trip()
        r_locked = client.post(
            "/api/v1/tasks",
            json={
                "agent": "codex",
                "text": "看图分析",
                "attach_screenshot": True,
                "attachment_frame_token": tok,
                "attachment_frame_seq": seq,
                "request_id": "req-shot-1",
            },
        )
        assert r_locked.status_code == 423, f"Expected 423, got {r_locked.status_code}: {r_locked.text}"

        # Resume -> stage frame again (E-Stop clears staged frames on stop, so test non-estop 400 preserving frame)
        pilot.stop_gate.resume()
        st2 = client.post("/api/v1/attachments/frame").json()
        tok2, seq2 = st2["frame_token"], st2["frame_seq"]

        # Invalid empty text -> 400, must NOT burn staged frame!
        r_bad = client.post(
            "/api/v1/tasks",
            json={
                "agent": "codex",
                "text": "   ",
                "attach_screenshot": True,
                "attachment_frame_token": tok2,
                "attachment_frame_seq": seq2,
                "request_id": "req-shot-2",
            },
        )
        assert r_bad.status_code == 400

        with patch("pilot.agents.discover_codex_bin", return_value=Path("codex.exe")):
            # First valid submit succeeds using tok2
            r1 = client.post(
                "/api/v1/tasks",
                json={
                    "agent": "codex",
                    "text": "看图分析",
                    "attach_screenshot": True,
                    "attachment_frame_token": tok2,
                    "attachment_frame_seq": seq2,
                    "request_id": "req-shot-2",
                },
            )
            assert r1.status_code == 200, f"Staged frame was prematurely consumed by 400! {r1.status_code}: {r1.text}"
            # Retry with EXACT SAME request_id + tok2 (simulating lost HTTP response) -> MUST deduplicate 200, NOT 409!
            r2 = client.post(
                "/api/v1/tasks",
                json={
                    "agent": "codex",
                    "text": "看图分析",
                    "attach_screenshot": True,
                    "attachment_frame_token": tok2,
                    "attachment_frame_seq": seq2,
                    "request_id": "req-shot-2",
                },
            )
            assert r2.status_code == 200, f"Retry with same request_id + screenshot failed with {r2.status_code}: {r2.text}"
            assert r2.json()["task"]["local_id"] == r1.json()["task"]["local_id"]
            assert codex_calls == 1


def test_v043_4_freefall_confirm_atomic_single_winner_and_generation_guard(tmp_path: Path) -> None:
    """Fix #4: Freefall confirm must enforce atomic single-winner approval AND reject stale-generation approval."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19973
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _rgb_frame(s, (10, 10, 10)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)
        pilot.brain.connected = True
        pilot.brain._ws = MagicMock()
        pilot.brain._ws.send = AsyncMock(return_value=None)

        def _confirm_replies() -> list[str]:
            return [
                str(call.args[0])
                for call in pilot.brain._ws.send.await_args_list
                if call.args and isinstance(call.args[0], str) and '"confirm.reply"' in call.args[0]
            ]

        # 1) Create a Freefall confirm at generation G, then trip & resume (advancing generation to G+2)
        gen_before = pilot.stop_gate.generation
        pilot.ledger.create_confirm(
            "ff_stale_gen",
            kind="freefall",
            summary="click 10 20",
            countdown_s=60,
            generation=gen_before,
        )
        # Simulate E-Stop + Resume without clearing that confirm row -> generation mismatch MUST reject approval!
        pilot.stop_gate.trip()
        pilot.stop_gate.resume()
        r_stale = client.post("/api/v1/confirm/ff_stale_gen", json={"approved": True})
        assert r_stale.status_code == 409, f"Stale-generation Freefall confirm was approved! {r_stale.status_code}: {r_stale.text}"
        assert len(_confirm_replies()) == 0

        # 2) Concurrent dual approval on a fresh Freefall confirm sends confirm.reply AT MOST ONCE!
        gen_now = pilot.stop_gate.generation
        pilot.ledger.create_confirm(
            "ff_race_1",
            kind="freefall",
            summary="click 30 40",
            countdown_s=60,
            generation=gen_now,
        )

        def _approve() -> int:
            return client.post("/api/v1/confirm/ff_race_1", json={"approved": True}).status_code

        with ThreadPoolExecutor(max_workers=2) as ex:
            f1, f2 = ex.submit(_approve), ex.submit(_approve)
            codes = sorted([f1.result(timeout=5), f2.result(timeout=5)])

        assert codes == [200, 409], f"Freefall confirm dual approval race! codes={codes}"
        assert len(_confirm_replies()) == 1


@pytest.mark.asyncio
async def test_v043_5_viewport_pause_emits_sse_and_estop_waits_for_spawning_subprocess(tmp_path: Path) -> None:
    """Fix #5: Target window disappearing publishes `viewport.updated` SSE; E-Stop waits for spawning proc cleanup."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19974
    cfg.keep_awake_on_active = False
    wd = tmp_path / "ws"
    wd.mkdir()
    cfg.agent_workdir = str(wd)

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s, target_hwnd=None: None)
    pilot = app.state.pilot
    try:
        # 5a) Lock viewport to window -> capture returns None -> transitions ok -> paused_unavailable AND publishes SSE!
        pilot.brain.set_viewport(4242, "TargetApp", focus=False)
        assert pilot.brain.viewport_status == "ok"
        res_frame = await pilot.brain.push_single_frame()
        assert res_frame is None
        assert pilot.brain.viewport_status == "paused_unavailable"
        vp_events = [e for e in pilot.bus.recent(10) if e.get("type") == "viewport.updated"]
        assert any(e.get("status") == "paused_unavailable" for e in vp_events), f"Missing paused viewport.updated SSE! events={vp_events}"

        # 5b) Codex subprocess mid-spawn during E-Stop: E-Stop MUST wait for spawned proc cleanup before returning!
        spawn_entered = asyncio.Event()
        release_spawn = asyncio.Event()
        killed_pids: list[int] = []

        async def slow_spawn(*a, **kw):
            spawn_entered.set()
            await release_spawn.wait()
            p = MagicMock()
            p.pid = 77889
            p.returncode = None
            p.wait = AsyncMock(return_value=-9)
            return p

        with (
            patch("pilot.agents.discover_codex_bin", return_value=Path("codex.exe")),
            patch("pilot.agents.asyncio.create_subprocess_exec", side_effect=slow_spawn),
            patch("pilot.agents._kill_pid_tree", side_effect=lambda pid: killed_pids.append(pid)),
        ):
            rec = await pilot.agents.submit("codex", "测试竞态", actor="pytest")
            await asyncio.wait_for(spawn_entered.wait(), timeout=3.0)
            stop_task = asyncio.create_task(pilot.agents.emergency_stop_all(actor="pytest"))
            await asyncio.sleep(0.05)
            # Release spawn AFTER E-Stop began -> E-Stop must await cleanup so killed_pids already contains 77889!
            release_spawn.set()
            stop_res = await asyncio.wait_for(stop_task, timeout=3.0)
            assert 77889 in killed_pids, f"E-Stop returned before cleaning up mid-spawn subprocess! res={stop_res}"
            assert pilot.ledger.get_task(rec["local_id"])["state"] == "stopped"
    finally:
        await pilot.agents.shutdown()
        pilot.ledger.close()
