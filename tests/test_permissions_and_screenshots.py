"""Regression tests for B1 (execution permission gating & Codex sandbox/workdir) and B2 (previewed screenshot binding & scope lock)."""

from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from pilot.config import load_or_create_config
from pilot.server import create_app
from pilot.win_input import CapturedFrame, capture_screen_jpeg


def _solid_frame(seq: int, rgb: tuple[int, int, int], hwnd: int | None = None) -> CapturedFrame:
    im = Image.new("RGB", (160, 100), color=rgb)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=95)
    return CapturedFrame(
        seq=seq,
        ts=time.monotonic(),
        jpeg=buf.getvalue(),
        width=160,
        height=100,
        display_id=1,
        screen_left=0,
        screen_top=0,
        screen_width=1600,
        screen_height=1000,
        target_hwnd=hwnd,
    )


def _pair(client: TestClient, name: str = "Phone") -> None:
    code = client.post("/api/v1/invites").json()["invite"]
    assert client.post("/api/v1/pair", json={"invite": code, "device_name": name}).status_code == 200


def test_b1_freefall_dry_run_never_launches_apps_or_browser(tmp_path: Path) -> None:
    """B1: Freefall dry-run / guide / omitted-mode-while-dry-run MUST NEVER launch apps or browser."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19998
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _solid_frame(s, (30, 30, 30)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)
        pilot.brain.connected = True
        pilot.brain.mode = "dry-run"
        pilot.brain.control_call = AsyncMock(return_value={"task_id": 101, "state": "active"})

        with (
            patch("pilot.desktop_actions.subprocess.Popen") as mock_popen,
            patch("pilot.desktop_actions._open_url_in_real_browser") as mock_browser,
        ):
            for text, mode in [
                ("打开记事本", "dry-run"),
                ("打开B站", "guide"),
                ("在B站搜Rust", None),
            ]:
                r = client.post("/api/v1/tasks", json={"agent": "freefall", "text": text, "mode": mode})
                assert r.status_code == 200, f"Unexpected status for {text}/{mode}: {r.text}"
            assert mock_popen.call_count == 0, f"Popen called {mock_popen.call_count} times during dry-run/guide!"
            assert mock_browser.call_count == 0, f"Browser opened {mock_browser.call_count} times during dry-run/guide!"
            assert pilot.brain.control_call.await_count == 3


def test_b1_codex_readonly_flags_resume_guard_and_workdir(tmp_path: Path) -> None:
    """B1: Codex read-only must pass `-s read-only` (NEVER --approve-for-me), refuse desktop fast-path,
    refuse resuming a writable thread in read-only mode, and refuse invalid agent_workdir (never Home).
    """
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19997
    cfg.keep_awake_on_active = False
    valid_dir = tmp_path / "workspace"
    valid_dir.mkdir()
    cfg.agent_workdir = str(valid_dir)
    cfg.codex_sandbox = "read-only"

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _solid_frame(s, (40, 40, 40)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)

        captured_cmds: list[list[str]] = []

        async def _fake_run_codex(local_id: int, cmd: list[str], img_tmp: Path | None, generation: int | None = None) -> None:
            captured_cmds.append(list(cmd))
            pilot.ledger.update_task(local_id, state="done", outcome="completed", reply="ok", session_id="thr_ro_1")
            if img_tmp and img_tmp.exists():
                img_tmp.unlink(missing_ok=True)

        pilot.agents._run_codex_proc = _fake_run_codex  # type: ignore[method-assign]

        with (
            patch("pilot.agents.discover_codex_bin", return_value=Path("codex.exe")),
            patch("pilot.desktop_actions.subprocess.Popen") as mock_popen,
            patch("pilot.desktop_actions._open_url_in_real_browser") as mock_browser,
        ):
            # 1) read-only MUST NOT run desktop fast-path AND must pass `-s read-only` without `--approve-for-me`
            r = client.post("/api/v1/tasks", json={"agent": "codex", "text": "打开记事本"})
            assert r.status_code == 200
            assert mock_popen.call_count == 0
            assert mock_browser.call_count == 0
            assert len(captured_cmds) == 1
            cmd = captured_cmds[0]
            assert "-s" in cmd and cmd[cmd.index("-s") + 1] == "read-only", f"Missing -s read-only in {cmd}"
            assert "--approve-for-me" not in cmd, f"--approve-for-me overrides read-only! cmd={cmd}"

            # 2) Resuming a workspace-write parent thread while in read-only MUST be rejected
            writable_parent = pilot.ledger.create_task(
                "改代码", agent="codex", session_id="thr_rw_1", mode="workspace-write", state="done"
            )
            r_bad_resume = client.post(
                f"/api/v1/tasks/{writable_parent['local_id']}/reply",
                json={"answer": "继续改"},
            )
            assert r_bad_resume.status_code == 403, f"Expected 403 rejecting writable resume in read-only, got {r_bad_resume.status_code}: {r_bad_resume.text}"

            # 3) Invalid/missing agent_workdir MUST NOT silently fall back to Path.home()
            pilot.cfg.agent_workdir = str(tmp_path / "does_not_exist_xyz")
            r_bad_dir = client.post("/api/v1/tasks", json={"agent": "codex", "text": "检查目录"})
            assert r_bad_dir.status_code in (400, 409), f"Expected error on missing workdir, got {r_bad_dir.status_code}"


def test_b2_staged_screenshot_binds_exact_previewed_frame_and_scope(tmp_path: Path) -> None:
    """B2: Preview frame A (red), advance screen to frame B (blue), submit -> Codex MUST receive frame A,
    and mismatched device / viewport change / missing stage token MUST be rejected with 0 invocations.
    """
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19996
    cfg.keep_awake_on_active = False
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg.agent_workdir = str(ws)

    frame_color = {"rgb": (220, 20, 20)}  # Frame A = RED

    def _cap(seq: int) -> CapturedFrame:
        return _solid_frame(seq, frame_color["rgb"])

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_cap)
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client, "PhoneA")

        # Second paired device
        code2 = client.post("/api/v1/invites").json()["invite"]
        client_b = TestClient(app)
        assert client_b.post("/api/v1/pair", json={"invite": code2, "device_name": "PhoneB"}).status_code == 200

        seen_pixels: list[tuple[int, int, int]] = []
        seen_paths: list[Path] = []

        async def _fake_codex(local_id: int, cmd: list[str], img_tmp: Path | None, generation: int | None = None) -> None:
            if img_tmp is not None:
                seen_paths.append(img_tmp)
                im = Image.open(img_tmp).convert("RGB")
                seen_pixels.append(im.getpixel((10, 10)))
                img_tmp.unlink(missing_ok=True)
            pilot.ledger.update_task(local_id, state="done", outcome="completed", reply="ok")

        pilot.agents._run_codex_proc = _fake_codex  # type: ignore[method-assign]

        with patch("pilot.agents.discover_codex_bin", return_value=Path("codex.exe")):
            # 1) Submitting attach_screenshot=True WITHOUT staging a previewed frame MUST fail (0 calls)
            r_nostage = client.post("/api/v1/tasks", json={"agent": "codex", "text": "看图", "attach_screenshot": True})
            assert r_nostage.status_code == 400
            assert len(seen_pixels) == 0

            # 2) Device A stages preview Frame A (RED)
            st = client.post("/api/v1/attachments/frame")
            assert st.status_code == 200
            tok_a = st.json()["frame_token"]
            seq_a = st.json()["frame_seq"]

            # 3) Screen changes to Frame B (BLUE) before user clicks send
            frame_color["rgb"] = (20, 40, 220)
            client.get("/api/v1/screen.jpg")

            # 4) Device B tries to misuse Device A's staged frame -> REJECTED!
            r_other = client_b.post(
                "/api/v1/tasks",
                json={
                    "agent": "codex",
                    "text": "偷用帧",
                    "attach_screenshot": True,
                    "attachment_frame_token": tok_a,
                    "attachment_frame_seq": seq_a,
                },
            )
            assert r_other.status_code in (400, 403, 409)
            assert len(seen_pixels) == 0

            # 5) Device A submits with staged Frame A -> Codex MUST receive RED (Frame A), NOT BLUE (Frame B)!
            r_ok = client.post(
                "/api/v1/tasks",
                json={
                    "agent": "codex",
                    "text": "分析红图",
                    "attach_screenshot": True,
                    "attachment_frame_token": tok_a,
                    "attachment_frame_seq": seq_a,
                },
            )
            assert r_ok.status_code == 200
            assert len(seen_pixels) == 1
            r_ch, _g, b_ch = seen_pixels[0]
            assert r_ch > 180 and b_ch < 60, f"Expected Frame A (RED), got RGB={seen_pixels[0]}"
            assert not seen_paths[0].exists(), "Temp screenshot file was not cleaned up!"

            # 6) Stage another frame, then change viewport -> old staged token invalidated!
            st2 = client.post("/api/v1/attachments/frame").json()
            with patch("pilot.brain_client.focus_window_by_hwnd", return_value=(True, "Edge")):
                client.post("/api/v1/viewport", json={"hwnd": 55555, "title": "Edge"})
            r_stale = client.post(
                "/api/v1/tasks",
                json={
                    "agent": "codex",
                    "text": "切窗后发旧图",
                    "attach_screenshot": True,
                    "attachment_frame_token": st2["frame_token"],
                    "attachment_frame_seq": st2["frame_seq"],
                },
            )
            assert r_stale.status_code in (400, 409)


def test_b2_missing_target_window_never_silently_expands_to_fullscreen() -> None:
    """B2: When target_hwnd is set and window is closed/minimized, capture MUST NOT silently fall back to full screen."""
    # Invalid HWND 0x7FFFFFFF does not exist on Windows
    res = capture_screen_jpeg(1, target_hwnd=0x7FFFFFFF, draw_cursor=False)
    assert res is None, f"Expected None when target window disappears, but got silent full-screen frame: {res}"
