"""Tests for Sharkode-grade features: real-desktop fast-path, window viewport, trackpad, IME paste, file upload."""

from __future__ import annotations

import io
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from pilot.config import load_or_create_config
from pilot.desktop_actions import try_instant_desktop_action, wrap_antigravity_prompt
from pilot.server import create_app
from pilot.win_input import CapturedFrame, list_visible_windows


def _dummy_frame(seq: int) -> CapturedFrame:
    im = Image.new("RGB", (320, 200), color=(25, 35, 50))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=60)
    return CapturedFrame(seq, time.monotonic(), buf.getvalue(), 320, 200, 1, 100, 50, 800, 600)


def test_instant_desktop_fast_path_and_antigravity_wrapper() -> None:
    r1 = try_instant_desktop_action("打开网页版抖音", execute=False)
    assert r1 is not None
    assert r1["kind"] == "browser_url"
    assert r1["url"] == "https://www.douyin.com"

    r2 = try_instant_desktop_action("在B站搜极客湾", execute=False)
    assert r2 is not None
    assert r2["kind"] == "browser_search"
    assert "search.bilibili.com" in r2["url"]

    r3 = try_instant_desktop_action("打开 https://github.com/openai", execute=False)
    assert r3 is not None and r3["url"] == "https://github.com/openai"

    # Complex multi-step requests MUST NOT hijack AI reasoning
    assert try_instant_desktop_action("打开网页版抖音并帮我搜索美食推荐", execute=False) is None
    assert try_instant_desktop_action("帮我写一个 Python 爬虫", execute=False) is None

    wrapped = wrap_antigravity_prompt("打开抖音并帮我找数码视频")
    assert "Start-Process" in wrapped
    assert "严禁使用内置网页浏览器" in wrapped
    assert "打开抖音并帮我找数码视频" in wrapped


def test_viewport_trackpad_ime_paste_and_upload_endpoints(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    with TestClient(app) as client:
        pilot = app.state.pilot
        code = client.post("/api/v1/invites").json()["invite"]
        assert client.post("/api/v1/pair", json={"invite": code, "device_name": "OnePlus"}).status_code == 200

        # 1) Window enumeration & viewport switch + watch toggle
        wres = client.get("/api/v1/windows")
        assert wres.status_code == 200
        assert wres.json()["ok"] is True
        assert wres.json()["viewport_title"] == "整块电脑屏幕"

        with patch("pilot.brain_client.focus_window_by_hwnd", return_value=(True, "抖音 - Edge")):
            vp = client.post("/api/v1/viewport", json={"hwnd": 99999, "title": "Edge", "watch": True})
            assert vp.status_code == 200
            data = vp.json()
            assert data["hwnd"] == 99999
            assert data["title"] == "抖音 - Edge"
            assert data["watch_active"] is True

        # Switch back to full screen
        vp_reset = client.post("/api/v1/viewport", json={"hwnd": None, "watch": False})
        assert vp_reset.status_code == 200
        assert vp_reset.json()["hwnd"] is None
        assert vp_reset.json()["watch_active"] is False

        # 2) Trackpad relative move, click_here, drag, scroll_here & Chinese IME paste_text
        pilot.executor.injector.move_rel = MagicMock()
        pilot.executor.injector.click_here = MagicMock()
        pilot.executor.injector.mouse_down_here = MagicMock()
        pilot.executor.injector.mouse_up_here = MagicMock()
        pilot.executor.injector.scroll_here = MagicMock()
        pilot.executor.injector.press_combo = MagicMock()

        assert client.post("/api/v1/input", json={"action": "move_rel", "dx": 18, "dy": -12}).status_code == 200
        pilot.executor.injector.move_rel.assert_called_once_with(18, -12)

        assert client.post("/api/v1/input", json={"action": "click_here"}).status_code == 200
        pilot.executor.injector.click_here.assert_called_once_with("left", 1)

        assert client.post("/api/v1/input", json={"action": "mouse_down_here"}).status_code == 200
        pilot.executor.injector.mouse_down_here.assert_called_once_with("left")

        assert client.post("/api/v1/input", json={"action": "mouse_up_here"}).status_code == 200
        pilot.executor.injector.mouse_up_here.assert_called_once_with("left")

        assert client.post("/api/v1/input", json={"action": "scroll_here", "dy": -3}).status_code == 200
        pilot.executor.injector.scroll_here.assert_called_once_with(0, -3)

        with patch("pilot.server.set_clipboard_text", return_value=True) as mock_cp:
            assert client.post("/api/v1/input", json={"action": "paste_text", "text": "你好电脑"}).status_code == 200
            mock_cp.assert_called_once_with("你好电脑")
            pilot.executor.injector.press_combo.assert_called_with(["ctrl", "v"])

        # 3) File/photo upload -> saved safely & copied as CF_HDROP
        with (
            patch("pilot.server.set_clipboard_files", return_value=True) as mock_hdrop,
            patch("pilot.server.Path.home", return_value=tmp_path),
        ):
            up = client.post(
                "/api/v1/upload",
                content=b"\x89PNG\r\n\x1a\nfakeimage",
                headers={"X-Filename": "..%2F..%2Fphoto.png", "X-Auto-Paste": "true"},
            )
            assert up.status_code == 200
            uj = up.json()
            assert uj["ok"] is True
            assert uj["filename"] == "photo.png"
            assert uj["pasted"] is True
            assert Path(uj["path"]).exists()
            mock_hdrop.assert_called_once()


def test_real_windows_list_visible_windows() -> None:
    wins = list_visible_windows()
    assert isinstance(wins, list)
    for w in wins:
        assert "hwnd" in w and "title" in w and "process" in w
