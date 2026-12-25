"""Tests for native desktop app UI routes, loopback security, window restore, and local controls."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from pilot.config import load_or_create_config
from pilot.server import create_app


def test_desktop_routes_are_loopback_only_and_functional(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.agent_workdir = str(tmp_path)
    cfg.brain_port = 19975
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False)
    pilot = app.state.pilot
    shown_calls: list[bool] = []
    pilot.set_show_desktop_callback(lambda: shown_calls.append(True))

    with TestClient(app) as client:
        # 1. /desktop serves the full standalone desktop control center locally
        r_desk = client.get("/desktop")
        assert r_desk.status_code == 200
        assert "掌舵" in r_desk.text and "Freefall Pilot" in r_desk.text
        assert "AI 工具中心" in r_desk.text
        assert "桌面灵动岛" in r_desk.text

        # 2. External/forwarded callers MUST be blocked with HTTP 403
        ext_hdrs = {"X-Forwarded-For": "203.0.113.55"}
        assert client.get("/desktop", headers=ext_hdrs).status_code == 403
        assert client.post("/api/v1/desktop/show", headers=ext_hdrs).status_code == 403
        assert client.get("/api/v1/local-tasks", headers=ext_hdrs).status_code == 403
        assert client.post("/api/v1/local-stop", headers=ext_hdrs).status_code == 403
        assert client.post("/api/v1/local-resume", headers=ext_hdrs).status_code == 403

        # 3. Single-instance restore invokes registered native window callback
        r_show = client.post("/api/v1/desktop/show")
        assert r_show.status_code == 200
        assert r_show.json()["shown"] is True
        assert len(shown_calls) == 1

        # 4. Local-info exposes estop_locked, data_dir, active_viewers
        info = client.get("/api/v1/local-info").json()
        assert info["estop_locked"] is False
        assert info["data_dir"]
        assert info["active_viewers"] == 0

        # 5. Local E-Stop & Resume work cleanly from desktop dashboard
        r_stop = client.post("/api/v1/local-stop")
        assert r_stop.status_code == 200
        assert client.get("/api/v1/local-info").json()["estop_locked"] is True

        r_res = client.post("/api/v1/local-resume")
        assert r_res.status_code == 200
        assert r_res.json()["estop_locked"] is False

        # 6. Local tasks endpoint returns list cleanly
        lt = client.get("/api/v1/local-tasks?limit=10").json()
        assert lt["ok"] is True
        assert isinstance(lt["tasks"], list)

        # 7. Invite supports explicit mode parameter
        inv = client.post("/api/v1/invites?mode=lan").json()
        assert inv["ok"] is True and inv["mode"] == "lan" and "/?invite=" in inv["pair_url"]
