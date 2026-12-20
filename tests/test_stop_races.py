"""Deterministic regression tests for A1 (emergency-stop race fencing) and A2 (honest stop receipts)."""

from __future__ import annotations

import asyncio
import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from pilot.config import load_or_create_config
from pilot.server import create_app
from pilot.win_input import CapturedFrame, WinInputInjector


def _dummy_frame(seq: int) -> CapturedFrame:
    im = Image.new("RGB", (320, 200), color=(20, 30, 40))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=60)
    return CapturedFrame(seq, time.monotonic(), buf.getvalue(), 320, 200, 1, 0, 0, 1920, 1080)


def _make_cfg(tmp_path: Path):
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19999
    cfg.keep_awake_on_active = False
    return cfg, cfg_path


def _pair_client(client: TestClient, pin: str | None = None) -> None:
    if pin:
        assert client.post("/api/v1/pin", json={"pin": pin}).status_code == 200
    code = client.post("/api/v1/invites").json()["invite"]
    assert client.post("/api/v1/pair", json={"invite": code, "device_name": "Phone"}).status_code == 200


def test_a1a_estop_after_copy_blocks_paste_and_enter(tmp_path: Path) -> None:
    """A1a: Relay pauses right after clipboard copy; concurrent /api/v1/stop must prevent Ctrl+V and Enter."""
    cfg, cfg_path = _make_cfg(tmp_path)

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair_client(client)

        copied_reached = threading.Event()
        allow_continue = threading.Event()
        key_calls: list[list[str]] = []

        pilot.executor.injector.press_combo = MagicMock(side_effect=lambda keys: key_calls.append(list(keys)))
        pilot.wake.wake = MagicMock(return_value={"ok": True, "app_id": "doubao", "name": "豆包", "action": "focused"})

        def _blocking_copy(_text: str) -> bool:
            copied_reached.set()
            assert allow_continue.wait(timeout=5.0), "test timed out waiting to release relay"
            return True

        with (
            patch("pilot.wake.focus_window_by_keywords", return_value=(True, "豆包")),
            patch("pilot.wake.get_foreground_window_info", return_value=(1001, "豆包", "doubao.exe")),
            patch("pilot.wake.set_clipboard_text", side_effect=_blocking_copy),
            patch("pilot.wake.time.sleep", return_value=None),
        ):
            t_res_box: list = []
            t_err_box: list = []

            def _submit_worker() -> None:
                try:
                    t_res_box.append(client.post("/api/v1/tasks", json={"agent": "doubao", "text": "测试防误发", "auto_send": True}))
                except Exception as exc:
                    t_err_box.append(exc)

            worker = threading.Thread(target=_submit_worker, daemon=True)
            worker.start()
            try:
                assert copied_reached.wait(timeout=5.0), "relay never reached copy pause point"
                stop_r = client.post("/api/v1/stop")
                assert stop_r.status_code == 200
                allow_continue.set()
                worker.join(timeout=5.0)
                assert not worker.is_alive(), "old relay thread did not return cleanly"
            finally:
                allow_continue.set()
                worker.join(timeout=3.0)

        assert not t_err_box
        assert key_calls == [], f"Expected 0 key presses after E-Stop, got: {key_calls}"
        assert stop_r.json().get("local_blocked") is True
        events = pilot.bus.recent(40)
        assert not any(e["type"] == "task.completed" for e in events), f"Unexpected task.completed in {events}"


def test_a1b_estop_after_paste_blocks_enter_even_after_resume(tmp_path: Path) -> None:
    """A1b: Pause right after Ctrl+V before Enter; E-Stop (and E-Stop + Resume) must prevent Enter."""
    cfg, cfg_path = _make_cfg(tmp_path)

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair_client(client)
        pilot.wake.wake = MagicMock(return_value={"ok": True, "app_id": "doubao", "name": "豆包", "action": "focused"})

        for round_idx, resume_before_release in enumerate((False, True)):
            if round_idx > 0:
                res_r = client.post("/api/v1/resume")
                assert res_r.status_code == 200 and res_r.json()["ok"] is True

            paste_done = threading.Event()
            allow_after_paste = threading.Event()
            key_calls: list[list[str]] = []

            def _press_side_effect(keys: list[str]) -> None:
                key_calls.append(list(keys))
                if keys == ["ctrl", "v"]:
                    paste_done.set()

            def _sleep_side_effect(sec: float) -> None:
                # Pause deterministically right after Ctrl+V (between paste and Enter)
                if paste_done.is_set() and not allow_after_paste.is_set():
                    assert allow_after_paste.wait(timeout=5.0), "timed out waiting to release after paste"

            pilot.executor.injector.press_combo = MagicMock(side_effect=_press_side_effect)

            with (
                patch("pilot.wake.focus_window_by_keywords", return_value=(True, "豆包")),
                patch("pilot.wake.get_foreground_window_info", return_value=(1001, "豆包", "doubao.exe")),
                patch("pilot.wake.set_clipboard_text", return_value=True),
                patch("pilot.wake.time.sleep", side_effect=_sleep_side_effect),
            ):
                resp_box: list = []

                def _worker() -> None:
                    resp_box.append(
                        client.post("/api/v1/tasks", json={"agent": "doubao", "text": f"round {round_idx}", "auto_send": True})
                    )

                worker = threading.Thread(target=_worker, daemon=True)
                worker.start()
                try:
                    assert paste_done.wait(timeout=5.0), f"round {round_idx}: Ctrl+V never ran"
                    stop_r = client.post("/api/v1/stop")
                    assert stop_r.status_code == 200
                    if resume_before_release:
                        # Even if user resumes control for new operations, stale-generation thread MUST NOT press Enter!
                        rr = client.post("/api/v1/resume")
                        assert rr.status_code == 200
                    allow_after_paste.set()
                    worker.join(timeout=5.0)
                    assert not worker.is_alive(), "old relay thread did not exit"
                finally:
                    allow_after_paste.set()
                    worker.join(timeout=3.0)

            assert key_calls == [["ctrl", "v"]], f"round {round_idx} (resume={resume_before_release}): got {key_calls}"
            assert stop_r.json().get("local_blocked") is True
            assert resp_box, "worker produced no response"
            task_data = resp_box[0].json().get("task") or {}
            assert "粘贴" in (task_data.get("reply") or ""), f"Expected reply mentioning possible paste: {task_data}"


def test_a1_resume_auth_confirm_atomicity_and_release_in_place(tmp_path: Path) -> None:
    """Verify stop-only token cannot resume, E-Stop cancels all confirm kinds,
    concurrent confirm approvals execute at most once, and release_all does not move cursor.
    """
    # 1) release_all releases held mouse IN PLACE (never moves cursor back to drag origin)
    inj = WinInputInjector()
    inj.move = MagicMock()
    inj._send = MagicMock()
    inj.held.mouse_button = "left"
    inj.held.mouse_down_pos = (10.0, 20.0)
    released = inj.release_all()
    assert "mouse_left" in released
    inj.move.assert_not_called()

    # 2) Server checks
    cfg, cfg_path = _make_cfg(tmp_path)

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair_client(client, pin="1234")
        pilot.launcher.execute_command = AsyncMock(return_value={"ok": True, "message": "done"})

        # Create a high-risk command confirm and a codex_sandbox confirm
        c1 = client.post("/api/v1/commands", json={"text": "锁屏"})
        assert c1.status_code == 409
        cid1 = c1.json()["confirm_id"]
        c2 = client.post("/api/v1/codex/sandbox", json={"sandbox": "danger-full-access"})
        assert c2.status_code == 409
        cid2 = c2.json()["confirm_id"]

        # E-Stop must cancel ALL pending confirm kinds and lock control
        stop_tok = cfg.get_stop_token()
        anon = TestClient(app)
        sr = anon.post("/api/v1/stop", headers={"X-Stop-Token": stop_tok})
        assert sr.status_code == 200
        assert pilot.ledger.get_confirm(cid1)["status"] == "cancelled"  # type: ignore[index]
        assert pilot.ledger.get_confirm(cid2)["status"] == "cancelled"  # type: ignore[index]

        # Stop-only token MUST NOT be able to resume!
        assert anon.post("/api/v1/resume", headers={"X-Stop-Token": stop_tok}).status_code == 401
        # Operations while E-Stop locked are rejected
        assert client.post("/api/v1/commands", json={"text": "音量加"}).status_code == 423
        assert client.post("/api/v1/input", json={"action": "click_here"}).status_code == 423

        # Paired device resumes cleanly -> low permissions kept, old confirms still dead
        res = client.post("/api/v1/resume")
        assert res.status_code == 200 and res.json()["ok"] is True
        assert client.post(f"/api/v1/confirm/{cid1}", json={"approved": True, "pin": "1234"}).status_code == 409

        # Concurrent dual approval on a fresh confirm executes at most ONCE
        c3 = client.post("/api/v1/commands", json={"text": "锁屏"})
        assert c3.status_code == 409
        cid3 = c3.json()["confirm_id"]
        pilot.launcher.execute_command.reset_mock()

        def _approve() -> int:
            return client.post(f"/api/v1/confirm/{cid3}", json={"approved": True, "pin": "1234"}).status_code

        with ThreadPoolExecutor(max_workers=2) as ex:
            f1, f2 = ex.submit(_approve), ex.submit(_approve)
            codes = sorted([f1.result(timeout=5), f2.result(timeout=5)])

        assert codes == [200, 409], f"Expected single winner [200, 409], got {codes}"
        assert pilot.launcher.execute_command.await_count == 1


def test_a2_honest_stop_receipt_when_external_unconfirmed(tmp_path: Path) -> None:
    """A2: Unmanaged brain failing stop AND active Antigravity conversation must return partial + stale_unknown."""
    cfg, cfg_path = _make_cfg(tmp_path)

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair_client(client)

        # Simulate active unmanaged Freefall task where WS & control channel BOTH fail
        t_ff = pilot.ledger.create_task("点按钮", agent="freefall", freefall_id=77, mode="dry-run", state="active")
        pilot.brain.connected = True
        pilot.brain._ws = MagicMock()
        pilot.brain._ws.send = AsyncMock(side_effect=RuntimeError("ws broken"))
        pilot.brain.control_call = AsyncMock(side_effect=RuntimeError("control unreachable"))

        # Simulate active Antigravity remote conversation (no cancel RPC exists)
        t_agy = pilot.ledger.create_task("查文档", agent="antigravity", session_id="conv-123", mode="原生直连", state="active")

        stop_r = client.post("/api/v1/stop")
        assert stop_r.status_code == 200
        body = stop_r.json()
        assert body["local_blocked"] is True
        assert body["stop_status"] == "partial"
        assert body["ok"] is False

        # Neither unconfirmed external task may be falsely marked 'stopped'!
        ff_after = pilot.ledger.get_task(t_ff["local_id"])
        agy_after = pilot.ledger.get_task(t_agy["local_id"])
        assert ff_after["state"] == "stale_unknown" and ff_after["outcome"] is None
        assert agy_after["state"] == "stale_unknown" and agy_after["outcome"] is None

        # stop.result event published ONCE (no duplicate from brain + router)
        stop_evts = [e for e in pilot.bus.recent(30) if e["type"] == "stop.result"]
        assert len(stop_evts) == 1


def test_a1_upload_autopaste_and_typing_midstream_estop(tmp_path: Path) -> None:
    """Supplementary A1: E-Stop right before upload auto-paste and mid-typing both halt cleanly."""
    cfg, cfg_path = _make_cfg(tmp_path)
    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair_client(client)

        # 1) Upload auto-paste halted by E-Stop right after CF_HDROP copy
        copied_ev = threading.Event()
        release_ev = threading.Event()
        paste_calls: list[list[str]] = []
        pilot.executor.injector.press_combo = MagicMock(side_effect=lambda k: paste_calls.append(list(k)))

        def _slow_hdrop(_paths):
            copied_ev.set()
            assert release_ev.wait(timeout=5.0)
            return True

        with (
            patch("pilot.server.set_clipboard_files", side_effect=_slow_hdrop),
            patch("pilot.server.Path.home", return_value=tmp_path),
        ):
            box: list = []

            def _up_worker():
                box.append(
                    client.post(
                        "/api/v1/upload",
                        content=b"hello-file",
                        headers={"X-Filename": "doc.txt", "X-Auto-Paste": "true"},
                    )
                )

            t = threading.Thread(target=_up_worker, daemon=True)
            t.start()
            try:
                assert copied_ev.wait(timeout=5.0)
                assert client.post("/api/v1/stop").status_code == 200
                release_ev.set()
                t.join(timeout=5.0)
            finally:
                release_ev.set()
                t.join(timeout=3.0)

        assert paste_calls == [], f"Upload auto-paste fired after E-Stop: {paste_calls}"
        assert box and box[0].status_code == 200 and box[0].json()["pasted"] is False

        # 2) Explicit resume then mid-typing E-Stop halts remaining characters
        assert client.post("/api/v1/resume").status_code == 200
        typed_chars: list[str] = []

        def _type_char(ch: str) -> None:
            typed_chars.append(ch)
            if len(typed_chars) == 2:
                # Trip gate mid-string to simulate concurrent E-Stop
                pilot.stop_gate.trip()

        pilot.executor.injector.type_unicode_char = MagicMock(side_effect=_type_char)
        tr = client.post("/api/v1/input", json={"action": "type", "text": "abcdefghij"})
        assert tr.status_code == 423
        assert typed_chars == ["a", "b"], f"Typing continued past E-Stop: {typed_chars}"
