"""Deterministic reproduction & regression tests for all 6 v0.4.2 architectural invariants."""

from __future__ import annotations

import asyncio
import io
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from pilot.config import load_or_create_config
from pilot.ledger import Ledger
from pilot.server import create_app
from pilot.stop_gate import StopGate
from pilot.win_input import CapturedFrame, CommandExecutor, KillSwitch


def _rgb_frame(seq: int, rgb: tuple[int, int, int], *, target_hwnd: int | None = None) -> CapturedFrame:
    im = Image.new("RGB", (64, 48), color=rgb)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=95)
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


def test_v042_1_estop_during_antigravity_dispatch_blocks_launch_and_conversation(tmp_path: Path) -> None:
    """Finding #1: E-Stop during Antigravity dispatch MUST block conversation launch even after fast-path returns None."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19981
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _rgb_frame(s, (10, 10, 10)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)

        entered_detect = threading.Event()
        release_detect = threading.Event()
        ag_post_calls: list[dict] = []

        def slow_detect(text: str, *, launcher_dir: Path | None = None):
            entered_detect.set()
            assert release_detect.wait(timeout=5.0), "timed out waiting for E-Stop"
            return None  # Not a fast-path command -> falls through to _submit_antigravity

        class FakeAsyncClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, **kw):
                ag_post_calls.append({"url": url, **kw})
                resp = MagicMock()
                resp.status_code = 200
                resp.json.return_value = {"conversation": {"id": "conv_should_not_exist"}}
                return resp

        submit_out: dict = {}

        def do_submit():
            r = client.post("/api/v1/tasks", json={"agent": "antigravity", "text": "分析代码结构"})
            submit_out["status"] = r.status_code
            submit_out["body"] = r.json()

        with (
            patch("pilot.agents.detect_instant_desktop_action", side_effect=slow_detect),
            patch.object(pilot.agents, "_antigravity_transport", return_value=("conversation_api", {"ls": "127.0.0.1:9"})),
            patch("pilot.agents.httpx.AsyncClient", FakeAsyncClient),
            patch.dict("os.environ", {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9", "ANTIGRAVITY_CSRF_TOKEN": "tok"}),
        ):
            t = threading.Thread(target=do_submit)
            t.start()
            try:
                assert entered_detect.wait(timeout=5.0)
                stop_r = client.post("/api/v1/stop")
                assert stop_r.status_code in (200, 503)
                assert pilot.stop_gate.is_stopped is True
            finally:
                release_detect.set()
            t.join(timeout=5.0)
            assert not t.is_alive()

        assert ag_post_calls == [], f"Antigravity launched AFTER E-Stop! calls={ag_post_calls}"
        # Task must NOT be active or completed
        for task in pilot.ledger.list_tasks(limit=10):
            assert task["state"] not in ("active", "done"), f"Old Antigravity task survived E-Stop: {task}"


@pytest.mark.asyncio
async def test_v042_2_resume_after_estop_never_resumes_old_type_or_drag_command() -> None:
    """Finding #2: Mid-typing E-Stop followed by Resume (dry-run) MUST NOT continue typing 'b', 'c'."""
    ks = KillSwitch()
    gate = StopGate(killswitch=ks)
    inj = MagicMock()
    typed: list[str] = []
    first_char_done = asyncio.Event()
    allow_continue = asyncio.Event()

    def fake_type(ch: str) -> None:
        typed.append(ch)
        if ch == "a":
            first_char_done.set()

    inj.type_unicode_char.side_effect = fake_type
    inj.release_all.return_value = []

    executor = CommandExecutor(injector=inj, killswitch=ks)

    frame = _rgb_frame(1, (20, 20, 20))
    orig_sleep = asyncio.sleep

    async def controlled_sleep(delay: float):
        if typed == ["a"] and not allow_continue.is_set():
            await allow_continue.wait()
        else:
            await orig_sleep(0)

    with patch("pilot.win_input.asyncio.sleep", side_effect=controlled_sleep):
        task = asyncio.create_task(
            executor.execute_wire_item({"cmd_id": "cmd_type", "line": 'type "abc"'}, frame, live=True)
        )
        await asyncio.wait_for(first_char_done.wait(), timeout=3.0)
        # Trip E-Stop AND then immediately resume (into dry-run) BEFORE old command wakes up!
        gate.trip()
        gate.resume()
        allow_continue.set()
        res = await asyncio.wait_for(task, timeout=3.0)

    assert typed == ["a"], f"Old type command continued after E-Stop+Resume! typed={typed}"
    assert res["ok"] is False
    assert inj.release_all.called

    # Also verify mid-drag E-Stop + Resume aborts remaining moves and releases IN PLACE (never moves to end x2, y2!)
    inj2 = MagicMock()
    moves: list[tuple[float, float]] = []
    first_move = asyncio.Event()
    allow_drag = asyncio.Event()

    def fake_move(x: float, y: float) -> None:
        moves.append((x, y))
        if len(moves) == 1:
            first_move.set()

    inj2.move.side_effect = fake_move
    inj2.release_all.return_value = ["mouse_left"]
    exec2 = CommandExecutor(injector=inj2, killswitch=ks)

    async def drag_sleep(delay: float):
        if len(moves) == 1 and not allow_drag.is_set():
            await allow_drag.wait()
        else:
            await orig_sleep(0)

    with patch("pilot.win_input.asyncio.sleep", side_effect=drag_sleep):
        drag_task = asyncio.create_task(
            exec2.execute_wire_item({"cmd_id": "cmd_drag", "line": "drag 10 10 50 50"}, frame, live=True)
        )
        await asyncio.wait_for(first_move.wait(), timeout=3.0)
        gate.trip()
        gate.resume()
        allow_drag.set()
        drag_res = await asyncio.wait_for(drag_task, timeout=3.0)

    assert len(moves) == 1, f"Old drag continued after E-Stop+Resume! moves={moves}"
    assert drag_res["ok"] is False
    inj2.mouse_up.assert_not_called()
    assert inj2.release_all.called


def test_v042_3_honest_stop_receipt_repeated_estop_brain_kill_failure_and_http_503(tmp_path: Path) -> None:
    """Finding #3: Repeated E-Stop stays partial while stale_unknown persists; failed brain kill stays partial; partial returns HTTP 503."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19982
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _rgb_frame(s, (10, 10, 10)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)

        # Case A: Unconfirmed external Freefall task -> 1st E-Stop partial (HTTP 503), 2nd E-Stop ALSO partial (HTTP 503)
        t = pilot.ledger.create_task("外部任务", agent="freefall", freefall_id=501, mode="drive", state="active")
        pilot.brain.connected = True
        pilot.brain._ws = MagicMock()
        pilot.brain._ws.send = AsyncMock(side_effect=RuntimeError("ws dead"))
        pilot.brain.control_call = AsyncMock(side_effect=RuntimeError("control dead"))

        r1 = client.post("/api/v1/stop")
        d1 = r1.json()
        assert r1.status_code == 503, f"Partial stop returned HTTP {r1.status_code}, legacy clients would think full stop succeeded!"
        assert d1["ok"] is False and d1["local_blocked"] is True and d1["stop_status"] == "partial"
        assert pilot.ledger.get_task(t["local_id"])["state"] == "stale_unknown"

        # Simulate disconnected brain on 2nd E-Stop while task is STILL stale_unknown
        pilot.brain.connected = False
        r2 = client.post("/api/v1/stop")
        d2 = r2.json()
        assert r2.status_code == 503, f"2nd E-Stop returned HTTP {r2.status_code} ({d2}) while stale_unknown unresolved!"
        assert d2["ok"] is False and d2["stop_status"] == "partial"
        assert pilot.ledger.get_task(t["local_id"])["state"] == "stale_unknown"

        # Case B: Managed brain process where taskkill, wait(), and proc.kill() ALL fail & poll() stays None!
        fake_proc = MagicMock()
        fake_proc.pid = 999999
        fake_proc.poll.return_value = None  # Still alive!
        fake_proc.wait.side_effect = TimeoutError("still alive")
        fake_proc.kill.side_effect = OSError("access denied")
        pilot.brain.spawn_brain = True
        pilot.brain._proc = fake_proc
        with patch("pilot.brain_client.subprocess.run", side_effect=OSError("taskkill failed")):
            assert pilot.brain._terminate_brain_process() is False, "_terminate_brain_process lied and returned True when process stayed alive!"


@pytest.mark.asyncio
async def test_v042_4_concurrent_viewport_switch_never_lets_stale_fullscreen_overwrite_window(tmp_path: Path) -> None:
    """Finding #4: Slow full-screen capture finishing AFTER switching to a window MUST NOT overwrite the window frame."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19983
    cfg.keep_awake_on_active = False

    red_started = threading.Event()
    release_red = threading.Event()
    app = create_app(cfg, cfg_path, spawn_brain=False)
    pilot = app.state.pilot
    try:
        def racing_capture(seq: int, *, target_hwnd: int | None = None) -> CapturedFrame | None:
            # Support both 1-arg and target_hwnd-aware capture
            hwnd = target_hwnd if target_hwnd is not None else pilot.brain.viewport_hwnd
            if hwnd is None:
                red_started.set()
                assert release_red.wait(timeout=5.0)
                return _rgb_frame(seq, (255, 0, 0), target_hwnd=None)
            return _rgb_frame(seq, (0, 0, 255), target_hwnd=hwnd)

        pilot.brain._capture_fn = racing_capture

        # 1) Start full-screen capture (RED, pauses mid-capture)
        t_red = asyncio.create_task(pilot.brain.push_single_frame())
        await asyncio.to_thread(red_started.wait, 5.0)

        # 2) Switch viewport to specific window & capture BLUE frame
        pilot.brain.set_viewport(4242, "Notepad", focus=False)
        blue_frame = await pilot.brain.push_single_frame()
        assert blue_frame is not None

        # 3) Release slow RED capture -> MUST be discarded as stale!
        release_red.set()
        await t_red

        latest = pilot.brain.latest_frame
        assert latest is not None
        assert pilot.brain.viewport_scope == "desktop_region"
        px = Image.open(io.BytesIO(latest.jpeg)).getpixel((10, 10))
        assert px[2] > 200 and px[0] < 50, f"Stale RED full-screen overwrote BLUE window frame! pixel={px}"
    finally:
        pilot.ledger.close()


def test_v042_5_antigravity_and_concurrent_request_id_dedup(tmp_path: Path) -> None:
    """Finding #5: Submitting identical request_id twice to Antigravity MUST create only 1 task and invoke backend once."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19984
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _rgb_frame(s, (10, 10, 10)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)
        post_count = 0

        class FakeAsyncClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, **kw):
                nonlocal post_count
                post_count += 1
                resp = MagicMock()
                resp.status_code = 200
                resp.json.return_value = {"conversation": {"id": f"conv_{post_count}"}}
                return resp

        with (
            patch("pilot.agents.detect_instant_desktop_action", return_value=None),
            patch.object(pilot.agents, "_antigravity_transport", return_value=("conversation_api", {"ls": "127.0.0.1:9"})),
            patch("pilot.agents.httpx.AsyncClient", FakeAsyncClient),
            patch.dict("os.environ", {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9", "ANTIGRAVITY_CSRF_TOKEN": "tok"}),
        ):
            r1 = client.post("/api/v1/tasks", json={"agent": "antigravity", "text": "分析日志", "request_id": "req-ag-dup-1"})
            r2 = client.post("/api/v1/tasks", json={"agent": "antigravity", "text": "分析日志", "request_id": "req-ag-dup-1"})
            assert r1.status_code == 200 and r2.status_code == 200
            id1 = r1.json()["task"]["local_id"]
            id2 = r2.json()["task"]["local_id"]
            assert id1 == id2, f"Duplicate Antigravity tasks created: {id1} vs {id2}"
            assert post_count == 1, f"Antigravity CreateConversation called {post_count} times instead of 1!"

            # Also verify concurrent duplicate request_id on Antigravity agy_cli!
            spawn_count = 0

            async def fake_spawn(*a, **kw):
                nonlocal spawn_count
                spawn_count += 1
                p = MagicMock()
                p.pid = 4321
                p.returncode = 0
                p.communicate = AsyncMock(return_value=(b"ok", b""))
                return p

            with (
                patch.object(pilot.agents, "_antigravity_transport", return_value=("agy_cli", {"bin": "agy.exe"})),
                patch("pilot.agents.asyncio.create_subprocess_exec", side_effect=fake_spawn),
            ):
                from concurrent.futures import ThreadPoolExecutor

                def _submit_agy():
                    return client.post("/api/v1/tasks", json={"agent": "antigravity", "text": "跑检查", "request_id": "req-agy-conc-1"})

                with ThreadPoolExecutor(max_workers=2) as ex:
                    fa, fb = ex.submit(_submit_agy), ex.submit(_submit_agy)
                    ra, rb = fa.result(timeout=5), fb.result(timeout=5)
                assert ra.status_code == 200 and rb.status_code == 200
                assert ra.json()["task"]["local_id"] == rb.json()["task"]["local_id"]
                assert spawn_count <= 1


def test_v042_6_reconcile_never_overwrites_previewed_guide_or_stopped_tasks(tmp_path: Path) -> None:
    """Finding #6: Background reconcile MUST NOT overwrite previewed (dry-run/guide) or stopped tasks back to completed."""
    ledger = Ledger(tmp_path / "pilot.sqlite")
    try:
        t_dry = ledger.create_task("演练任务", agent="freefall", freefall_id=101, mode="dry-run", state="done")
        ledger.update_task(t_dry["local_id"], outcome="previewed")

        t_guide = ledger.create_task("引导任务", agent="freefall", freefall_id=102, mode="guide", state="done")
        ledger.update_task(t_guide["local_id"], outcome="previewed")

        t_stop = ledger.create_task("已停任务", agent="freefall", freefall_id=103, mode="drive", state="stopped")
        ledger.update_task(t_stop["local_id"], outcome="stopped")

        # Brain reports raw done/completed for all three
        brain_tasks = [
            {"task_id": 101, "state": "done", "outcome": "completed", "notes": ["preview ok"]},
            {"task_id": 102, "state": "done", "outcome": "completed", "notes": ["guide ok"]},
            {"task_id": 103, "state": "done", "outcome": "completed", "notes": ["late done"]},
        ]
        ledger.reconcile_brain_tasks(brain_tasks)

        r_dry = ledger.get_task(t_dry["local_id"])
        r_guide = ledger.get_task(t_guide["local_id"])
        r_stop = ledger.get_task(t_stop["local_id"])
        assert r_dry["state"] == "done" and r_dry["outcome"] == "previewed", f"dry-run corrupted: {r_dry}"
        assert r_guide["state"] == "done" and r_guide["outcome"] == "previewed", f"guide corrupted: {r_guide}"
        assert r_stop["state"] == "stopped" and r_stop["outcome"] == "stopped", f"stopped corrupted: {r_stop}"
    finally:
        ledger.close()
