"""Isolated tests for v0.7.0 Multi-AI Workbench: Ollama chat, Parallel Compare, Cross-AI Handoff, Git Worktree, and Window Dock."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pilot.config import PilotConfig
from pilot.server import create_app
from pilot.worktree import (
    create_task_worktree,
    discard_worktree,
    get_worktree_diff,
    git_repo_info,
    merge_worktree_to_main,
)


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(["git", "-C", str(repo_dir), "init"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    (repo_dir / "README.md").write_text("hello pilot\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    subprocess.run(
        ["git", "-C", str(repo_dir), "-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", "init"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )


def test_git_worktree_full_lifecycle_and_dirty_main_safety(tmp_path: Path) -> None:
    repo = tmp_path / "demo_repo"
    data_dir = tmp_path / "pilot_data"
    _init_git_repo(repo)

    info = git_repo_info(repo)
    assert info["is_git"] is True
    assert info["clean"] is True

    wt = create_task_worktree(repo, data_dir, task_id=42)
    wt_path = Path(wt["worktree_path"])
    branch = wt["branch"]
    assert wt_path.exists() and branch.startswith("pilot/task-42-")

    # Make isolated edits inside worktree (main repo stays untouched!)
    (wt_path / "README.md").write_text("hello pilot\nupdated in worktree\n", encoding="utf-8")
    (wt_path / "new_feature.py").write_text("VALUE = 123\n", encoding="utf-8")
    assert (repo / "README.md").read_text(encoding="utf-8") == "hello pilot\n"
    assert not (repo / "new_feature.py").exists()

    diff = get_worktree_diff(wt_path)
    assert diff["ok"] is True
    assert diff["has_changes"] is True
    assert "updated in worktree" in diff["diff_text"]
    assert "VALUE = 123" in diff["diff_text"]

    # Dirty main repo MUST refuse merge safely without clobbering user's edits
    (repo / "README.md").write_text("unsaved manual edit\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="未提交"):
        merge_worktree_to_main(repo, wt_path, branch)

    # Restore clean main repo -> merge succeeds and cleans up worktree + branch!
    (repo / "README.md").write_text("hello pilot\n", encoding="utf-8")
    merged = merge_worktree_to_main(repo, wt_path, branch, commit_msg="feat: apply task 42")
    assert merged["ok"] is True and merged["merged"] is True
    assert "updated in worktree" in (repo / "README.md").read_text(encoding="utf-8")
    assert (repo / "new_feature.py").read_text(encoding="utf-8") == "VALUE = 123\n"
    assert not wt_path.exists()

    # Create second worktree and discard cleanly
    wt2 = create_task_worktree(repo, data_dir, task_id=43)
    wt2_path = Path(wt2["worktree_path"])
    (wt2_path / "junk.txt").write_text("discard me", encoding="utf-8")
    disc = discard_worktree(repo, wt2_path, wt2["branch"])
    assert disc["ok"] is True and disc["discarded"] is True
    assert not wt2_path.exists()
    assert not (repo / "junk.txt").exists()


def test_ollama_stream_compare_handoff_and_estop_invariants(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cfg = PilotConfig(data_dir=str(tmp_path / "data"), agent_workdir=str(repo))
    cfg_path = tmp_path / "data" / "config.json"

    import pilot.agents.ollama as ollama_mod
    import pilot.agents.router as router_mod

    fake_probe = lambda *a, **kw: {
        "online": True,
        "base_url": "http://127.0.0.1:11434",
        "models": ["qwen3-vl:4b", "llama3:8b"],
        "default_model": "qwen3-vl:4b",
    }
    monkeypatch.setattr(ollama_mod, "probe_ollama", fake_probe)
    monkeypatch.setattr(router_mod, "probe_ollama", fake_probe)

    received_payloads: list[dict[str, Any]] = []

    class _FakeStreamResp:
        status_code = 200

        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            model = self._payload["model"]
            last_user = self._payload["messages"][-1]["content"]
            chunks = [f"[{model}] 收到：", last_user[:30]]
            for ch in chunks:
                await asyncio.sleep(0.01)
                yield json.dumps({"model": model, "message": {"role": "assistant", "content": ch}, "done": False})
            yield json.dumps({"model": model, "message": {"role": "assistant", "content": ""}, "done": True})

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method: str, url: str, json: dict[str, Any]):
            received_payloads.append(json)
            return _FakeStreamResp(json)

    monkeypatch.setattr(ollama_mod.httpx, "AsyncClient", _FakeAsyncClient)

    app = create_app(cfg, cfg_path, spawn_brain=False)
    with TestClient(app) as client:
        # 1) Workbench state includes Ollama with real models + git repo status
        st = client.get("/api/v1/workbench/state").json()
        assert st["ok"] is True
        assert st["git"]["is_git"] is True
        ol_tool = next((t for t in st["tools"] if t["id"] == "ollama"), None)
        assert ol_tool is not None and ol_tool["available"] is True
        assert "qwen3-vl:4b" in ol_tool["available_models"]

        # 2) Direct Ollama send + streaming reply
        r1 = client.post("/api/v1/workbench/send", json={"agent": "ollama", "text": "你好本地模型", "requested_model": "llama3:8b"})
        assert r1.status_code == 200
        lid1 = r1.json()["task"]["local_id"]

        deadline = time.monotonic() + 3.0
        task1 = None
        while time.monotonic() < deadline:
            cur = app.state.pilot.ledger.get_task(lid1)
            if cur and cur["state"] == "done":
                task1 = cur
                break
            time.sleep(0.04)
        assert task1 is not None and task1["state"] == "done"
        assert "[llama3:8b]" in (task1["reply"] or "")

        # 3) Multi-turn follow-up reply preserves conversation history
        r2 = client.post(f"/api/v1/workbench/reply/{lid1}", json={"answer": "继续展开第二点"})
        assert r2.status_code == 200
        lid2 = r2.json()["task"]["local_id"]
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            cur = app.state.pilot.ledger.get_task(lid2)
            if cur and cur["state"] == "done":
                break
            time.sleep(0.04)
        assert len(received_payloads) >= 2
        assert len(received_payloads[-1]["messages"]) == 3  # prior user + prior assistant + new user

        # 4) Cross-AI Handoff forwards original prompt + reply cleanly
        r_hf = client.post(
            "/api/v1/workbench/handoff",
            json={"source_local_id": lid1, "target_agent": "ollama", "instruction": "请挑刺审查", "requested_model": "qwen3-vl:4b"},
        )
        assert r_hf.status_code == 200
        hf_task = r_hf.json()["task"]
        assert hf_task["parent_local_id"] == lid1
        assert "跨 AI 协同交接" in hf_task["text"]
        assert "请挑刺审查" in hf_task["text"]

        # 5) Parallel Compare (ChatALL-style) groups tasks under compare_group
        r_cmp = client.post(
            "/api/v1/workbench/compare",
            json={"text": "对比一下方案 A 和方案 B", "agents": ["ollama", "codex"]},
        )
        assert r_cmp.status_code == 200
        cmp_data = r_cmp.json()
        assert cmp_data["ok"] is True
        assert cmp_data["compare_group"].startswith("cmp_")
        assert len(cmp_data["tasks"]) >= 1
        assert cmp_data["tasks"][0]["compare_group"] == cmp_data["compare_group"]

        # 6) Workbench SSE stream subscribes cleanly (tuple unpack regression guard!)
        with client.stream("GET", "/api/v1/workbench/events") as sse_resp:
            assert sse_resp.status_code == 200
            first_line = next(sse_resp.iter_lines())
            assert "hello" in first_line

        # 7) E-Stop blocks workbench send, handoff, compare, AND window dock (HTTP 423!)
        stop_r = client.post("/api/v1/local-stop")
        assert stop_r.status_code == 200
        assert client.post("/api/v1/workbench/send", json={"agent": "ollama", "text": "blocked"}).status_code == 423
        assert client.post("/api/v1/workbench/compare", json={"text": "blocked", "agents": ["ollama", "codex"]}).status_code == 423
        assert client.post("/api/v1/workbench/dock", json={"app_id": "doubao", "action": "split"}).status_code == 423
        assert client.post("/api/v1/workbench/voice/start").status_code == 423


def test_desktop_local_mic_voice_privacy_and_intent_flow(tmp_path: Path, monkeypatch) -> None:
    import io
    import struct
    import wave

    from pilot.mic_recorder import compute_pcm16_level, pcm16_to_wav

    # 1) Pure PCM level & RIFF WAV encoding checks
    silence = b"\x00\x00" * 800
    loud = struct.pack("<800h", *([8000, -8000] * 400))
    assert compute_pcm16_level(silence) == 0.0
    assert compute_pcm16_level(loud) > 0.5
    wav_bytes = pcm16_to_wav(loud)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert (wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()) == (1, 2, 16000, 800)

    cfg = PilotConfig(data_dir=str(tmp_path / "data"))
    app = create_app(cfg, tmp_path / "data" / "config.json", spawn_brain=False)

    class _FakeMic:
        def __init__(self) -> None:
            self.recording = False
            self.cancelled = False

        def status(self) -> dict[str, Any]:
            return {
                "recording": self.recording,
                "elapsed_s": 1.2 if self.recording else 0.0,
                "level": 0.42 if self.recording else 0.0,
                "mic_available": True,
                "mic_count": 1,
                "last_error": "",
            }

        def start(self) -> dict[str, Any]:
            self.recording = True
            self.cancelled = False
            return self.status()

        def stop(self) -> tuple[bytes, float]:
            self.recording = False
            return wav_bytes, 1.2

        def cancel(self) -> None:
            self.recording = False
            self.cancelled = True

    fake_mic = _FakeMic()
    app.state.pilot.mic = fake_mic
    monkeypatch.setattr(app.state.pilot.asr, "available", lambda: True)

    async def _fake_launcher_offline(_wav: bytes) -> dict[str, Any]:
        return {"ok": False, "text": "", "message": "本地引擎不可达"}

    async def _fake_asr_transcribe(_wav: bytes) -> dict[str, Any]:
        return {"ok": True, "text": "让豆包帮我润色这段话"}

    monkeypatch.setattr(app.state.pilot.launcher, "transcribe_wav", _fake_launcher_offline)
    monkeypatch.setattr(app.state.pilot.asr, "transcribe_wav", _fake_asr_transcribe)

    with TestClient(app) as client:
        # 2) Loopback-only privacy gate: remote clients MUST get 403 on all PC mic routes!
        remote_hdr = {"X-Forwarded-For": "203.0.113.9"}
        assert client.get("/api/v1/workbench/voice/status", headers=remote_hdr).status_code == 403
        assert client.post("/api/v1/workbench/voice/start", headers=remote_hdr).status_code == 403
        assert client.post("/api/v1/workbench/voice/stop", json={}, headers=remote_hdr).status_code == 403

        # 3) Local PC start -> status -> stop -> offline SenseVoice + deterministic voice intent
        r_start = client.post("/api/v1/workbench/voice/start")
        assert r_start.status_code == 200 and r_start.json()["recording"] is True
        r_st = client.get("/api/v1/workbench/voice/status")
        assert r_st.status_code == 200 and r_st.json()["recording"] is True and r_st.json()["level"] == 0.42

        r_stop = client.post("/api/v1/workbench/voice/stop", json={"cancel": False, "resolve_intent": True})
        assert r_stop.status_code == 200
        data = r_stop.json()
        assert data["ok"] is True
        assert data["text"] == "让豆包帮我润色这段话"
        assert data["intent"]["kind"] == "oneshot_delegate"
        assert data["intent"]["target_agent"] == "doubao"
        assert "润色这段话" in data["intent"]["payload"]

        # 4) Cancel discards cleanly without invoking ASR
        assert client.post("/api/v1/workbench/voice/start").status_code == 200
        r_can = client.post("/api/v1/workbench/voice/stop", json={"cancel": True})
        assert r_can.status_code == 200 and r_can.json()["cancelled"] is True
        assert fake_mic.cancelled is True
