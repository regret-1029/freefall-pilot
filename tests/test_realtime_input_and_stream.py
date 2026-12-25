"""Tests for low-latency WebSocket input, held WASD key safety, pixel-exact move_rel, and event-driven MJPEG."""

from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from pilot.config import load_or_create_config
from pilot.server import create_app
from pilot.win_input import CapturedFrame, WinInputInjector


def _dummy_frame(seq: int) -> CapturedFrame:
    im = Image.new("RGB", (320, 200), color=(30, 40, 55))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=60)
    return CapturedFrame(seq, time.monotonic(), buf.getvalue(), 320, 200, 1, 0, 0, 1920, 1080)


def _pair_android(client: TestClient) -> str:
    code = client.post("/api/v1/invites").json()["invite"]
    r = client.post("/api/v1/pair", json={"invite": code, "device_name": "Phone", "client": "android"})
    assert r.status_code == 200
    return str(r.json()["token"])


def test_input_ws_auth_fencing_and_release_on_disconnect(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19951
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    pilot = app.state.pilot
    inj = pilot.executor.injector
    inj.move_rel = MagicMock()
    inj.key_down = MagicMock()
    inj.key_up = MagicMock()
    inj.click_here = MagicMock()
    inj.release_all = MagicMock(return_value=[])

    with TestClient(app) as client:
        # 1) Unauthenticated WS must be rejected (4401)
        with pytest.raises(WebSocketDisconnect) as exc_unauth:
            with client.websocket_connect("/api/v1/input/ws"):
                pass
        assert exc_unauth.value.code == 4401

        tok = _pair_android(client)
        headers = {"X-Pilot-Token": tok}

        # 2) Public tunnel mode rejects WS direct input (4403)
        pilot.cfg.public_tunnel_mode = True
        with pytest.raises(WebSocketDisconnect) as exc_pub:
            with client.websocket_connect("/api/v1/input/ws", headers=headers):
                pass
        assert exc_pub.value.code == 4403
        pilot.cfg.public_tunnel_mode = False

        # 3) Authenticated WS delivers move_rel, key_down, key_up, click_here & releases all on close
        with client.websocket_connect("/api/v1/input/ws", headers=headers) as ws:
            ws.send_json({"a": "move_rel", "dx": 5, "dy": -3})
            ws.send_json({"a": "key_down", "key": "w"})
            ws.send_json({"a": "key_up", "key": "w"})
            ws.send_json({"a": "click_here", "button": "left"})

            # Trip E-Stop: next move_rel must be rejected with locked=True and release_all called!
            pilot.stop_gate.trip()
            ws.send_json({"a": "move_rel", "dx": 99, "dy": 99})
            reply = ws.receive_json()
            assert reply == {"ok": False, "locked": True}

        inj.move_rel.assert_called_once_with(5, -3)
        inj.key_down.assert_called_once_with("w")
        inj.key_up.assert_called_once_with("w")
        inj.click_here.assert_called_once_with("left", 1)
        assert inj.release_all.call_count >= 2  # once on E-Stop lock, once in finally on disconnect


def test_http_key_down_up_and_estop_block(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19952
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    pilot = app.state.pilot
    inj = pilot.executor.injector
    inj.key_down = MagicMock()
    inj.key_up = MagicMock()
    inj.release_all = MagicMock(return_value=[])

    with TestClient(app) as client:
        tok = _pair_android(client)
        hdrs = {"X-Pilot-Token": tok}

        assert client.post("/api/v1/input", json={"action": "key_down", "key": "a"}, headers=hdrs).status_code == 200
        assert client.post("/api/v1/input", json={"action": "key_up", "key": "a"}, headers=hdrs).status_code == 200
        inj.key_down.assert_called_once_with("a")
        inj.key_up.assert_called_once_with("a")

        pilot.stop_gate.trip()
        assert client.post("/api/v1/input", json={"action": "key_down", "key": "w"}, headers=hdrs).status_code == 423


@pytest.mark.asyncio
async def test_wait_next_frame_wakes_immediately(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19953
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    brain = app.state.pilot.brain
    await brain.push_single_frame()
    first_seq = brain.latest_frame.seq

    async def _push_soon() -> None:
        await asyncio.sleep(0.02)
        await brain.push_single_frame()

    t0 = time.monotonic()
    pusher = asyncio.create_task(_push_soon())
    nxt = await brain.wait_next_frame(first_seq, timeout=1.0)
    await pusher
    elapsed = time.monotonic() - t0
    assert nxt is not None and nxt.seq > first_seq
    assert elapsed < 0.25, f"Expected immediate event wakeup, took {elapsed:.3f}s"
    app.state.pilot.ledger.close()


def test_move_rel_uses_exact_physical_delta() -> None:
    inj = WinInputInjector()
    sent: list[tuple[int, int]] = []
    inj._virtual_screen = lambda: (0, 0, 2560, 1600)  # type: ignore[method-assign]
    inj._send = lambda items: sent.append((items[0].mi.dx, items[0].mi.dy))  # type: ignore[method-assign]

    with patch("pilot.win32_injector.get_cursor_pos", return_value=(1000, 500)):
        inj.move_rel(4, -2)

    assert len(sent) == 1
    # Exact normalized coords for (1004, 498) on 2560x1600
    expected_x = int(round(1004 * 65535 / 2559))
    expected_y = int(round(498 * 65535 / 1599))
    assert sent[0] == (expected_x, expected_y)


def test_builtin_voice_commands_and_stream_quality_presets(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19954
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    pilot = app.state.pilot
    inj = pilot.executor.injector
    inj.press_combo = MagicMock()
    inj.scroll_here = MagicMock()
    inj.click_here = MagicMock()

    async def _offline_launcher(text: str, confirm: bool = False):
        return {"ok": False, "message": "voice-ai-launcher 不可达"}

    pilot.launcher.execute_command = _offline_launcher  # type: ignore[method-assign]

    with TestClient(app) as client:
        tok = _pair_android(client)
        hdrs = {"X-Pilot-Token": tok}

        # Stream quality switching: default auto -> hd -> smooth -> ultra alias
        st0 = client.get("/api/v1/status", headers=hdrs).json()
        assert st0["brain"]["stream_quality"] == "auto"
        vp = client.post("/api/v1/viewport", json={"quality": "hd"}, headers=hdrs).json()
        assert vp["ok"] is True and vp["stream_quality"] == "hd"
        vp2 = client.post("/api/v1/viewport", json={"quality": "smooth"}, headers=hdrs).json()
        assert vp2["ok"] is True and vp2["stream_quality"] == "smooth"
        vp3 = client.post("/api/v1/viewport", json={"quality": "ultra"}, headers=hdrs).json()
        assert vp3["ok"] is True and vp3["stream_quality"] == "native"

        # Built-in voice commands work without external voice-ai-launcher
        r1 = client.post("/api/v1/commands", json={"text": "调大音量"}, headers=hdrs)
        assert r1.status_code == 200 and r1.json()["ok"] is True
        inj.press_combo.assert_called_with(["volume_up"])

        r2 = client.post("/api/v1/commands", json={"text": "向下滚动"}, headers=hdrs)
        assert r2.status_code == 200 and r2.json()["ok"] is True
        inj.scroll_here.assert_called_once_with(0, -6)

        r3 = client.post("/api/v1/commands", json={"text": "左键点击"}, headers=hdrs)
        assert r3.status_code == 200 and r3.json()["ok"] is True
        inj.click_here.assert_called_once_with("left", 1)

        # "打开浏览器" uses ShellExecute/startfile (never crashes with WinError 2 on msedge.exe)
        with patch("pilot.desktop_actions.os.startfile", create=True) as mock_startfile:
            r_browser = client.post("/api/v1/commands", json={"text": "打开浏览器"}, headers=hdrs)
            assert r_browser.status_code == 200 and r_browser.json()["ok"] is True
            mock_startfile.assert_called_once_with("msedge.exe")

        # UIPI elevated target window returns actionable 403 explanation instead of silent drop
        with patch("pilot.api.routes_remote.foreground_uipi_blocked", return_value=(True, "贝锐蒲公英")):
            r_uipi = client.post("/api/v1/input", json={"action": "click", "nx": 0.5, "ny": 0.5}, headers=hdrs)
            assert r_uipi.status_code == 403
            assert "管理员权限" in r_uipi.json()["detail"]

        # E-Stop blocks built-in voice commands (423)
        pilot.stop_gate.trip()
        assert client.post("/api/v1/commands", json={"text": "静音"}, headers=hdrs).status_code == 423


def test_ws_screen_stream_ack_and_single_shot_voice_command(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19955
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    pilot = app.state.pilot
    inj = pilot.executor.injector
    inj.press_combo = MagicMock()

    async def _offline_launcher(*args, **kwargs):
        return {"ok": False, "message": "voice-ai-launcher 不可达"}

    async def _fast_asr(_wav: bytes):
        return {"ok": True, "text": "调大音量"}

    pilot.launcher.execute_command = _offline_launcher  # type: ignore[method-assign]
    pilot.launcher.transcribe_wav = _offline_launcher  # type: ignore[method-assign]
    pilot.asr.available = lambda: True  # type: ignore[method-assign]
    pilot.asr.transcribe_wav = _fast_asr  # type: ignore[method-assign]

    with TestClient(app) as client:
        tok = _pair_android(client)
        hdrs = {"X-Pilot-Token": tok}

        # 1. Single-shot voice command (?execute=1) transcribes AND executes in ONE HTTP call
        r = client.post("/api/v1/transcribe?execute=1", content=b"RIFFFAKEWAV", headers=hdrs)
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True and body["text"] == "调大音量"
        assert body["executed"] is True and body["exec_ok"] is True
        inj.press_combo.assert_called_with(["volume_up"])

        # 2. Zero-bufferbloat WS binary screen stream sends JPEG and isolates per-viewer quality cleanly
        with client.websocket_connect("/api/v1/screen/ws?quality=turbo", headers=hdrs) as ws:
            raw_jpg = ws.receive_bytes()
            assert raw_jpg.startswith(b"\xff\xd8") and raw_jpg.endswith(b"\xff\xd9")
            # Viewer quality is isolated to _stream_viewers (does NOT clobber global stream_quality)
            assert any(v["quality"] == "turbo" for v in pilot.brain._stream_viewers.values())
            ws.send_text("q:hd:2")
            raw_jpg2 = ws.receive_bytes()
            assert raw_jpg2.startswith(b"\xff\xd8") and raw_jpg2.endswith(b"\xff\xd9")
            assert any(v["quality"] == "hd" for v in pilot.brain._stream_viewers.values())
