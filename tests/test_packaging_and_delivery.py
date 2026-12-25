"""Tests for D1/D2: version unity, portable defaults, CLI onboarding, APK provenance & Web fallback."""

from __future__ import annotations

import hashlib
import io
import json
import re
import time
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from pilot import __version__
from pilot.cli import main as cli_main
from pilot.config import PilotConfig, load_or_create_config
from pilot.server import create_app
from pilot.win_input import CapturedFrame


def _dummy_frame(seq: int) -> CapturedFrame:
    im = Image.new("RGB", (160, 100), color=(20, 30, 40))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=70)
    return CapturedFrame(seq, time.monotonic(), buf.getvalue(), 160, 100, 1, 0, 0, 1600, 1000)


def test_d1_d2_version_unity_and_no_personal_paths() -> None:
    repo = Path(__file__).resolve().parent.parent
    pyproject = (repo / "pyproject.toml").read_text(encoding="utf-8")
    m_py = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
    assert m_py and m_py.group(1) == __version__ == "0.6.2"
    assert 'pilot = ["web/*"]' in pyproject

    gradle = (repo / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    assert f'versionName = "{__version__}"' in gradle
    m_vc = re.search(r"versionCode\s*=\s*(\d+)", gradle)
    assert m_vc and int(m_vc.group(1)) >= 18

    # Default config & example config must not leak author-specific paths
    assert PilotConfig().agent_workdir == ""
    cfg_example = json.loads((repo / "config.example.json").read_text(encoding="utf-8"))
    assert cfg_example.get("agent_workdir") == ""

    for rel in (
        "pilot/config.py",
        "pilot/wake.py",
        "config.example.json",
        "scripts/install_autostart.ps1",
        "scripts/start_pilot.ps1",
        "android/gradle.properties",
        "docs/M-1B-feasibility-matrix.md",
        "docs/M0-test-report.md",
        "README.md",
        "README_ZH.md",
    ):
        text = (repo / rel).read_text(encoding="utf-8")
        assert not re.search(r"[A-Za-z]:\\Users\\[^\\\s\"'<>]+", text), f"Hardcoded user profile path leaked in {rel}"
        assert "org.gradle.java.home=" not in text, f"Machine-specific Gradle JDK path leaked in {rel}"
        assert r"D:\Ollama" not in text, f"Personal Ollama drive path leaked in {rel}"
        assert r"D:\AndroidSdk" not in text, f"Personal Android SDK path leaked in {rel}"
        assert "Eclipse Adoptium" not in text, f"Personal JDK path leaked in {rel}"


def test_d1_cli_set_workdir_and_info_warnings(tmp_path: Path, capsys) -> None:
    cfg_file = tmp_path / "config.json"
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()

    # Before set-workdir: info reports agent_workdir_valid=False and actionable warning
    rc = cli_main(["--config", str(cfg_file), "info"])
    assert rc == 0
    info1 = json.loads(capsys.readouterr().out)
    assert info1["version"] == __version__
    assert info1["agent_workdir_valid"] is False
    assert any("agent_workdir" in w for w in info1["warnings"])

    # After set-workdir: warning clears
    rc2 = cli_main(["--config", str(cfg_file), "set-workdir", str(work_dir)])
    assert rc2 == 0
    capsys.readouterr()
    rc3 = cli_main(["--config", str(cfg_file), "info"])
    assert rc3 == 0
    info2 = json.loads(capsys.readouterr().out)
    assert info2["agent_workdir_valid"] is True
    assert Path(info2["agent_workdir"]).resolve() == work_dir.resolve()
    assert not any("agent_workdir" in w for w in info2["warnings"])


def test_d2_apk_provenance_get_head_and_web_fallback(tmp_path: Path, monkeypatch) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19991
    cfg.keep_awake_on_active = False

    # Case 1: No APK present -> /pair shows Web fallback, /app.apk GET & HEAD return 404
    monkeypatch.setattr("pilot.server.APK_PATH", tmp_path / "missing.apk")
    monkeypatch.delenv("PILOT_APK_PATH", raising=False)
    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=_dummy_frame)
    assert app.version == __version__
    with TestClient(app) as client:
        info = client.get("/api/v1/local-info").json()
        assert info["version"] == __version__
        assert info["apk_available"] is False
        assert info["agent_workdir_valid"] is False
        assert client.get("/app.apk").status_code == 404
        assert client.head("/app.apk").status_code == 404
        pair_html = client.get("/pair")
        assert pair_html.status_code == 200
        assert "webFallbackCard" in pair_html.text

        # Case 2: Debug APK present -> GET/HEAD return 200 with exact length & debug provenance
        fake_apk = tmp_path / "freefall-pilot.apk"
        payload = b"PK\x03\x04FAKE_DEBUG_APK_PAYLOAD" * 64
        fake_apk.write_bytes(payload)
        expected_sha = hashlib.sha256(payload).hexdigest()
        monkeypatch.setattr("pilot.server.APK_PATH", fake_apk)

        info2 = client.get("/api/v1/local-info").json()
        assert info2["apk_available"] is True
        assert info2["apk_sha256"] == expected_sha
        assert info2["apk_build_type"] == "debug"
        assert "内测" in info2["apk_build_label"]

        h = client.head("/app.apk")
        g = client.get("/app.apk")
        assert h.status_code == 200 and g.status_code == 200
        assert int(h.headers["content-length"]) == len(payload)
        assert g.content == payload

        # Case 2b: OTA metadata in /api/v1/status & loopback-only /api/v1/apk/notify broadcast
        sidecar = tmp_path / "freefall-pilot.apk.json"
        sidecar.write_text(
            json.dumps({"version": "9.9.9", "version_code": 99, "build_type": "debug"}),
            encoding="utf-8",
        )
        inv = client.post("/api/v1/invites").json()["invite"]
        tok = client.post("/api/v1/pair", json={"invite": inv, "device_name": "ota-phone", "client": "android"}).json()["token"]
        st_apk = client.get("/api/v1/status", headers={"X-Pilot-Token": tok}).json()["apk"]
        assert st_apk["available"] is True
        assert st_apk["version"] == "9.9.9"
        assert st_apk["version_code"] == 99
        assert st_apk["sha256"] == expected_sha
        assert client.post("/api/v1/apk/notify", headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 403
        notify_res = client.post("/api/v1/apk/notify")
        assert notify_res.status_code == 200
        assert notify_res.json()["published"] is True
        assert notify_res.json()["version_code"] == 99

        # Case 3: /api/v1/workdir is loopback-only and persists valid directories
        wd = tmp_path / "codex_project"
        wd.mkdir()
        assert client.post(
            "/api/v1/workdir",
            json={"workdir": str(wd)},
            headers={"X-Forwarded-For": "203.0.113.9"},
        ).status_code == 403
        r_wd = client.post("/api/v1/workdir", json={"workdir": str(wd)})
        assert r_wd.status_code == 200
        assert r_wd.json()["agent_workdir_valid"] is True
        assert client.get("/api/v1/local-info").json()["agent_workdir_valid"] is True


def test_tray_icon_generation(tmp_path: Path) -> None:
    from pilot.tray import create_tray_image, export_ico

    img = create_tray_image(64)
    assert img.size == (64, 64) and img.mode == "RGBA"
    ico = tmp_path / "app.ico"
    export_ico(ico)
    assert ico.exists() and ico.stat().st_size > 100


def test_tunnel_classifies_physical_lan_mesh_vpn_and_filters_proxy_tun() -> None:
    from pilot.tunnel import classify_local_networks, parse_windows_ipconfig

    sample = """
Ethernet adapter cfw-tap:
   IPv4 Address. . . . . . . . . . . : 198.18.0.1
   Default Gateway . . . . . . . . . : 198.18.0.2

Ethernet adapter VirtualBox Host-Only Network:
   IPv4 Address. . . . . . . . . . . : 192.168.56.1

Unknown adapter Tailscale:
   IPv4 Address. . . . . . . . . . . : 100.88.1.5

Wireless LAN adapter WLAN:
   IPv4 Address. . . . . . . . . . . : 192.168.1.25
   Default Gateway . . . . . . . . . : 192.168.1.1
"""
    adapters = parse_windows_ipconfig(sample)
    net = classify_local_networks(
        adapters=adapters,
        tailscale_info={"installed": True, "connected": True, "dns_name": "demo.ts.net", "ips": ["100.88.1.5"]},
    )
    assert net["lan_ips"][0] == "192.168.1.25"
    assert "198.18.0.1" not in net["lan_ips"]
    assert "192.168.56.1" not in net["lan_ips"]
    assert net["vpn_ips"] == ["100.88.1.5"]
    assert net["vpn_provider"] == "tailscale"


async def test_cloud_updater_latest_json_and_sha256_enforcement(tmp_path: Path, monkeypatch) -> None:
    import asyncio
    from pilot.updater import CloudUpdater, build_release_urls, compare_versions
    from pilot.api.state import _resolve_apk_path

    assert compare_versions("0.4.12", "0.4.11") > 0
    assert compare_versions("0.4.12", "0.4.9") > 0
    assert compare_versions("0.4.12", "0.4.12") == 0
    urls = build_release_urls("regret-1029/freefall-pilot", "latest.json")
    assert urls[0] == "https://github.com/regret-1029/freefall-pilot/releases/latest/download/latest.json"
    assert any("gh-proxy.com" in u for u in urls)

    cfg, _ = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.update_repo = "regret-1029/freefall-pilot"
    updater = CloudUpdater(cfg, tmp_path)

    fake_apk_bytes = b"PK\x03\x04CLOUD_OTA_APK" * 128
    good_sha = hashlib.sha256(fake_apk_bytes).hexdigest()
    manifest = {
        "version": "9.9.0",
        "version_code": 99,
        "tag": "v9.9.0",
        "apk": {"name": "freefall-pilot.apk", "size_bytes": len(fake_apk_bytes), "sha256": good_sha},
        "win_zip": {"name": "FreefallPilot-v9.9.0-win64.zip", "size_bytes": 1000, "sha256": "a" * 64},
    }

    # Verify _download_verified rejects missing/invalid SHA-256 without hitting network
    ok_bad, msg_bad = await updater._download_verified(["https://example.invalid/a.apk"], tmp_path / "bad.apk", "")
    assert ok_bad is False and "SHA-256" in msg_bad

    # Mock check_latest + _download_verified to test cloud APK promotion & _resolve_apk_path precedence
    async def _fake_check(*, force: bool = False, cache_ttl_s: float = 3600.0):
        return {
            "ok": True,
            "latest_version": "9.9.0",
            "latest_version_code": 99,
            "pc_update_available": True,
            "apk": {
                "name": "freefall-pilot.apk",
                "version": "9.9.0",
                "version_code": 99,
                "sha256": good_sha,
                "urls": ["https://mock.local/freefall-pilot.apk"],
            },
        }

    async def _fake_dl(urls, dest: Path, exp_sha: str):
        assert exp_sha == good_sha
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(fake_apk_bytes)
        return True, urls[0]

    monkeypatch.setattr(updater, "check_latest", _fake_check)
    monkeypatch.setattr(updater, "_download_verified", _fake_dl)

    sync = await updater.sync_cloud_apk_to_local(local_version_code=18)
    assert sync["synced"] is True and sync["version_code"] == 99

    # Older bundled APK (code 18) must be overridden by cloud-synced APK (code 99)
    old_bundled = tmp_path / "bundled.apk"
    old_bundled.write_bytes(b"OLD")
    (tmp_path / "bundled.apk.json").write_text(json.dumps({"version_code": 18}), encoding="utf-8")
    monkeypatch.setattr("pilot.server.APK_PATH", old_bundled)
    monkeypatch.delenv("PILOT_APK_PATH", raising=False)
    resolved = _resolve_apk_path(tmp_path)
    assert resolved is not None and resolved.parent.name == "updates"


def test_windows_background_subprocesses_use_create_no_window(monkeypatch) -> None:
    """Prevent console-window flashing in --noconsole GUI FreefallPilot.exe during polling."""
    import subprocess
    import pilot.tunnel as tunnel_mod

    seen_flags: list[int] = []

    class _FakeProc:
        returncode = 0
        stdout = json.dumps({"BackendState": "Stopped", "Self": {"Online": False, "TailscaleIPs": []}})

    def _fake_run(cmd, **kwargs):
        seen_flags.append(int(kwargs.get("creationflags", 0)))
        return _FakeProc()

    monkeypatch.setattr(tunnel_mod.shutil, "which", lambda name: r"C:\Program Files\Tailscale\tailscale.exe")
    monkeypatch.setattr(tunnel_mod.subprocess, "run", _fake_run)
    monkeypatch.setattr(tunnel_mod, "_TS_CACHE_VAL", None)
    monkeypatch.setattr(tunnel_mod, "_TS_CACHE_TS", 0.0)

    r1 = tunnel_mod.detect_tailscale(ttl_s=15.0)
    r2 = tunnel_mod.detect_tailscale(ttl_s=15.0)
    assert r1["installed"] is True and r2["installed"] is True
    assert len(seen_flags) == 1, "detect_tailscale must cache results to avoid repeated spawning"
    expected_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert seen_flags[0] == expected_flag, "detect_tailscale must set CREATE_NO_WINDOW on Windows"

    # Also verify brain supervisor taskkill passes CREATE_NO_WINDOW
    sup_src = (Path(__file__).resolve().parent.parent / "pilot" / "brain" / "supervisor.py").read_text(encoding="utf-8")
    assert '["taskkill"' in sup_src
    tk_idx = sup_src.index('["taskkill"')
    assert "CREATE_NO_WINDOW" in sup_src[tk_idx : tk_idx + 360]
