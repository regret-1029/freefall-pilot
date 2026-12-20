"""End-to-end API, auth, cookie, scoped stop-token, PIN confirm, public-tunnel, and launcher tests."""

from __future__ import annotations

import importlib.util
import io
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from pilot.config import load_or_create_config
from pilot.server import create_app
from pilot.win_input import CapturedFrame


def _dummy_frame(seq: int) -> CapturedFrame:
    im = Image.new("RGB", (320, 200), color=(30, 40, 50))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=60)
    return CapturedFrame(seq, time.monotonic(), buf.getvalue(), 320, 200, 1, 0, 0, 1920, 1080)


def test_full_api_security_and_workflows(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    with TestClient(app) as client:
        pilot = app.state.pilot
        # Mock launcher command execution so tests never execute real OS shutdowns
        pilot.launcher.execute_command = AsyncMock(return_value={"ok": True, "message": "mock executed"})
        pilot.launcher.status = AsyncMock(return_value={"online": True})

        # 1) Static & PWA assets serve cleanly
        assert client.get("/").status_code == 200
        assert client.get("/manifest.webmanifest").status_code == 200
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/pair").status_code == 200

        # 2) Unauthenticated API access must fail with 401
        assert client.get("/api/v1/status").status_code == 401
        assert client.get("/api/v1/tasks").status_code == 401
        assert client.post("/api/v1/stop").status_code == 401

        # 2) /pair and /api/v1/pin must reject forwarded/non-loopback traffic
        assert client.get("/pair", headers={"CF-Connecting-IP": "203.0.113.5"}).status_code == 403
        assert client.post("/api/v1/pin", json={"pin": "1234"}, headers={"X-Forwarded-For": "203.0.113.5"}).status_code == 403

        # 3) Local PC sets PIN and creates 1-time invite
        assert client.post("/api/v1/pin", json={"pin": "258970"}).status_code == 200
        inv = client.post("/api/v1/invites").json()
        assert inv["ok"] is True
        code = inv["invite"]

        # 4) Mobile pairs with invite -> HttpOnly cookie set; reuse fails
        pr = client.post("/api/v1/pair", json={"invite": code, "device_name": "OnePlus-Test"})
        assert pr.status_code == 200
        device_id = pr.json()["device"]["device_id"]
        assert "pilot_session" in pr.cookies
        assert "token" not in pr.json()  # Web client stays HttpOnly cookie-only
        assert client.post("/api/v1/pair", json={"invite": code}).status_code == 403

        # 4b) Native Android client pair returns device + stop tokens (separate client to keep cookie clean)
        code2 = client.post("/api/v1/invites").json()["invite"]
        android_client = TestClient(app)
        apr = android_client.post("/api/v1/pair", json={"invite": code2, "device_name": "OnePlus-Native", "client": "android"})
        assert apr.status_code == 200
        assert apr.json().get("token") and apr.json().get("stop_token")

        # 4c) Manual touch input endpoint (mock injector)
        from unittest.mock import MagicMock
        pilot.executor.injector.click = MagicMock()
        ir = client.post("/api/v1/input", json={"action": "click", "nx": 0.5, "ny": 0.5})
        assert ir.status_code == 200 and pilot.executor.injector.click.called

        # 5) Status & screen snapshot work with cookie (zero tokens in URL!)
        st = client.get("/api/v1/status")
        assert st.status_code == 200 and st.json()["pin_configured"] is True
        jpg = client.get("/api/v1/screen.jpg")
        assert jpg.status_code == 200 and jpg.content.startswith(b"\xff\xd8")

        # 6) Scoped stop-only token works ONLY on /api/v1/stop
        stop_tok = cfg.get_stop_token()
        anon = TestClient(app)
        assert anon.get("/api/v1/status", headers={"X-Stop-Token": stop_tok}).status_code == 401
        assert anon.post("/api/v1/tasks", json={"text": "x"}, headers={"X-Stop-Token": stop_tok}).status_code == 401
        sr = anon.post("/api/v1/stop", headers={"X-Stop-Token": stop_tok})
        assert sr.status_code == 200 and sr.json()["ok"] is True
        # Stop-only token cannot resume; paired client must explicitly resume after E-Stop
        assert anon.post("/api/v1/resume", headers={"X-Stop-Token": stop_tok}).status_code == 401
        assert client.post("/api/v1/commands", json={"text": "音量加"}).status_code == 423
        assert client.post("/api/v1/resume").status_code == 200

        # 7) Deny-list command is hard-blocked (403)
        assert client.post("/api/v1/commands", json={"text": "format C:"}).status_code == 403

        # 8) Low-risk command executes immediately
        low = client.post("/api/v1/commands", json={"text": "音量加"})
        assert low.status_code == 200 and low.json()["risk"] == "low"

        # 9) High-risk command returns 409 -> wrong PIN fails 403 -> right PIN succeeds
        hi = client.post("/api/v1/commands", json={"text": "关机"})
        assert hi.status_code == 409
        cid = hi.json()["confirm_id"]
        assert client.post(f"/api/v1/confirm/{cid}", json={"approved": True, "pin": "999999"}).status_code == 403
        ok_hi = client.post(f"/api/v1/confirm/{cid}", json={"approved": True, "pin": "258970"})
        assert ok_hi.status_code == 200 and ok_hi.json()["confirm"]["status"] == "approved"

        # 10) Public tunnel mode hard-blocks high-risk commands, drive mode, AND direct /api/v1/input
        pilot.cfg.public_tunnel_mode = True
        assert client.post("/api/v1/commands", json={"text": "关机"}).status_code == 403
        assert client.post("/api/v1/mode", json={"mode": "drive"}).status_code == 403
        assert client.post("/api/v1/input", json={"action": "press", "keys": ["win", "r"]}).status_code == 403
        pilot.cfg.public_tunnel_mode = False

        # 11) Switching to drive returns 409 confirm; rejecting needs NO PIN
        md = client.post("/api/v1/mode", json={"mode": "drive"})
        assert md.status_code == 409
        mcid = md.json()["confirm_id"]
        rej = client.post(f"/api/v1/confirm/{mcid}", json={"approved": False})
        assert rej.status_code == 200 and rej.json()["confirm"]["status"] == "rejected"

        # 12) needs_input -> answer creates child task with parent_local_id
        orig = pilot.ledger.create_task("发邮件请假", mode="dry-run", freefall_id=50, state="done")
        pilot.ledger.update_task(orig["local_id"], outcome="needs_input", question="发给谁？")
        pilot.brain.connected = True
        pilot.brain.control_call = AsyncMock(return_value={"task_id": 51, "state": "active"})
        ans = client.post(f"/api/v1/tasks/{orig['local_id']}/answer", json={"answer": "发给张老师"})
        assert ans.status_code == 200
        child = ans.json()["task"]
        assert child["parent_local_id"] == orig["local_id"]
        assert "张老师" in child["text"]

        # 13) Revoking device immediately invalidates cookie
        assert client.post(f"/api/v1/devices/{device_id}/revoke").status_code == 200
        assert client.get("/api/v1/status").status_code == 401

        # 14) Audit trail captured key actions
        audit = client.get("/api/v1/audit", headers={"X-Pilot-Internal": cfg.get_internal_token()}).json()["entries"]
        actions = {e["action"] for e in audit}
        assert {"pair", "command_denied", "command_exec", "task_answer", "revoke_device"} <= actions


def test_rate_limiter_429_on_api(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.keep_awake_on_active = False
    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    with TestClient(app) as client:
        hdrs = {"CF-Connecting-IP": "198.51.100.77"}
        for _ in range(5):
            r = client.get("/api/v1/status", headers=hdrs)
            assert r.status_code == 401
        r6 = client.get("/api/v1/status", headers=hdrs)
        assert r6.status_code == 429


def test_voice_launcher_remote_freefall_blocks_unattended_terminal(monkeypatch) -> None:
    """Verifies updated voice-ai-launcher refuses remote popup when pilot is unreachable."""
    import sys

    mod_path = Path.home() / ".voice-ai-launcher" / "app_indexer.py"
    if not mod_path.exists():
        pytest.skip("voice-ai-launcher not installed")
    spec = importlib.util.spec_from_file_location("vl_app_indexer", mod_path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    assert spec and spec.loader
    sys.modules["vl_app_indexer"] = mod
    try:
        spec.loader.exec_module(mod)
        monkeypatch.setattr(mod, "_try_dispatch_via_pilot", lambda text: None)
        with pytest.raises(RuntimeError, match="freefall-pilot"):
            mod.dispatch_freefall_task("测试任务", remote=True)
    finally:
        sys.modules.pop("vl_app_indexer", None)


def test_voice_launcher_remote_server_hardening() -> None:
    """Verifies voice-ai-launcher remote_server.py compiles and exposes new hardening features."""
    src = Path.home() / ".voice-ai-launcher" / "remote_server.py"
    if not src.exists():
        pytest.skip("voice-ai-launcher not installed")
    text = src.read_text(encoding="utf-8")
    assert 'self.bind_mode = str(cfg.get("bind", "lan"))' in text
    assert 'self.bind_host = "127.0.0.1" if self.bind_mode == "loopback" else "0.0.0.0"' in text
    assert 'elif path == "/api/transcribe":' in text
    assert 'elif path == "/api/rotate_token":' in text
    assert "vl_session=" in text
    assert "dispatch_freefall_task(res.payload, remote=True)" in text
