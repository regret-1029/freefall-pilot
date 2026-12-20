"""Regression tests for C1 (honest unified outcomes/events/watch/confirm attribution) and C2 (follow-up & idempotency)."""

from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from pilot.config import load_or_create_config
from pilot.server import create_app
from pilot.win_input import CapturedFrame


def _solid_frame(seq: int, rgb: tuple[int, int, int]) -> CapturedFrame:
    im = Image.new("RGB", (160, 100), color=rgb)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=80)
    return CapturedFrame(seq, time.monotonic(), buf.getvalue(), 160, 100, 1, 0, 0, 1600, 1000)


def _pair(client: TestClient) -> None:
    code = client.post("/api/v1/invites").json()["invite"]
    assert client.post("/api/v1/pair", json={"invite": code, "device_name": "Phone"}).status_code == 200


def test_c1_outcomes_events_watch_and_confirm_attribution(tmp_path: Path) -> None:
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19995
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _solid_frame(s, (10, 10, 10)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)
        pilot.wake.wake = MagicMock(return_value={"ok": True, "app_id": "doubao", "name": "豆包", "action": "focused"})
        pilot.executor.injector.press_combo = MagicMock()

        # 1) Copy-only relay -> done / copied + task.relayed (NEVER task.completed!)
        with (
            patch("pilot.wake.focus_window_by_keywords", return_value=(True, "豆包")),
            patch("pilot.wake.get_foreground_window_info", return_value=(1001, "豆包", "doubao.exe")),
            patch("pilot.wake.set_clipboard_text", return_value=True),
            patch("pilot.wake.time.sleep", return_value=None),
        ):
            r_copy = client.post("/api/v1/tasks", json={"agent": "doubao", "text": "仅复制测试", "auto_send": False})
            assert r_copy.status_code == 200
            t_copy = r_copy.json()["task"]
            assert t_copy["state"] == "done" and t_copy["outcome"] == "copied"
            assert pilot.executor.injector.press_combo.call_count == 0
            ev_copy = [e for e in pilot.bus.recent(10) if e.get("local_id") == t_copy["local_id"]]
            assert any(e["type"] == "task.relayed" for e in ev_copy)
            assert not any(e["type"] == "task.completed" for e in ev_copy)

            # 2) Auto-send relay -> done / sent_unconfirmed + task.relayed
            r_sent = client.post("/api/v1/tasks", json={"agent": "doubao", "text": "发送测试", "auto_send": True})
            assert r_sent.status_code == 200
            t_sent = r_sent.json()["task"]
            assert t_sent["state"] == "done" and t_sent["outcome"] == "sent_unconfirmed"
            ev_sent = [e for e in pilot.bus.recent(10) if e.get("local_id") == t_sent["local_id"]]
            assert any(e["type"] == "task.relayed" for e in ev_sent)

        # 3) Foreground mismatch -> failed / error + task.failed
        with (
            patch("pilot.wake.focus_window_by_keywords", return_value=(False, "")),
            patch("pilot.wake.get_foreground_window_info", return_value=(9, "微信", "weixin.exe")),
            patch("pilot.wake.set_clipboard_text", return_value=True),
            patch("pilot.wake.time.sleep", return_value=None),
            patch("pilot.wake._monotonic", side_effect=[0.0, 0.1, 5.0]),
        ):
            r_fail = client.post("/api/v1/tasks", json={"agent": "doubao", "text": "防误发测试", "auto_send": True})
            assert r_fail.status_code == 200
            t_fail = r_fail.json()["task"]
            assert t_fail["state"] == "failed" and t_fail["outcome"] == "error"
            ev_fail = [e for e in pilot.bus.recent(10) if e.get("local_id") == t_fail["local_id"]]
            assert any(e["type"] == "task.failed" for e in ev_fail)

        # 4) Antigravity instant open -> done / launch_requested + task.relayed
        with patch("pilot.desktop_actions._open_url_in_real_browser") as mock_open:
            r_open = client.post("/api/v1/tasks", json={"agent": "antigravity", "text": "打开网页版抖音"})
            assert r_open.status_code == 200
            t_open = r_open.json()["task"]
            assert t_open["state"] == "done" and t_open["outcome"] == "launch_requested"
            assert mock_open.call_count == 1
            ev_open = [e for e in pilot.bus.recent(10) if e.get("local_id") == t_open["local_id"]]
            assert any(e["type"] == "task.relayed" for e in ev_open)

        # 5) Completed (real assistant reply) -> done / completed + task.completed (ledger re-read verified)
        t_comp = pilot.ledger.create_task("写测试", agent="codex", mode="read-only", state="active")
        pilot.ledger.update_task(t_comp["local_id"], state="done", outcome="completed", reply="已完成分析")
        pilot.bus.publish("task.completed", local_id=t_comp["local_id"], agent="codex", state="done", outcome="completed")
        re_comp = pilot.ledger.get_task(t_comp["local_id"])
        assert re_comp["state"] == "done" and re_comp["outcome"] == "completed"

        # 6) Needs input -> done / needs_input
        t_need = pilot.ledger.create_task("删哪个", agent="freefall", mode="dry-run", state="active")
        pilot.ledger.update_task(t_need["local_id"], state="done", outcome="needs_input", question="请确认目标")
        re_need = pilot.ledger.get_task(t_need["local_id"])
        assert re_need["state"] == "done" and re_need["outcome"] == "needs_input"

        # 7) Confirmed stop -> stopped / stopped
        t_stop = pilot.ledger.create_task("长任务", agent="codex", mode="read-only", state="active")
        pilot.ledger.update_task(t_stop["local_id"], state="stopped", outcome="stopped")
        re_stop = pilot.ledger.get_task(t_stop["local_id"])
        assert re_stop["state"] == "stopped" and re_stop["outcome"] == "stopped"

        # 8) Unverified state -> stale_unknown / NULL (must clear any stale outcome!)
        t_stale = pilot.ledger.create_task("外部任务", agent="antigravity", mode="conversation_api", state="active")
        pilot.ledger.update_task(t_stale["local_id"], outcome="completed")
        pilot.ledger.update_task(t_stale["local_id"], state="stale_unknown", outcome=None, stale_reason="unconfirmed")
        re_stale = pilot.ledger.get_task(t_stale["local_id"])
        assert re_stale["state"] == "stale_unknown" and re_stale["outcome"] is None

        # 9) Window watch black->white->stillness emits neutral "画面暂时稳定", never mutates task
        pilot.brain.set_watch(True)
        assert pilot.brain._tick_window_watch(_solid_frame(1, (0, 0, 0)), now=10.0) == (False, "")
        assert pilot.brain._tick_window_watch(_solid_frame(2, (250, 250, 250)), now=12.0) == (False, "")
        assert pilot.brain._tick_window_watch(_solid_frame(3, (250, 250, 250)), now=14.0) == (False, "")
        ready, title = pilot.brain._tick_window_watch(_solid_frame(4, (250, 250, 250)), now=18.5)
        assert ready is True and title == "整块电脑屏幕"
        # Confirm previous tasks were untouched upon ledger re-read
        assert pilot.ledger.get_task(t_copy["local_id"])["outcome"] == "copied"
        assert pilot.ledger.get_task(t_sent["local_id"])["outcome"] == "sent_unconfirmed"
        assert pilot.ledger.get_task(t_fail["local_id"])["outcome"] == "error"
        assert pilot.ledger.get_task(t_open["local_id"])["outcome"] == "launch_requested"


@pytest.mark.asyncio
async def test_c1_freefall_previewed_and_multi_task_confirm_attribution(tmp_path: Path) -> None:
    """Freefall dry-run emits previewed (not completed), and confirms never grab a Codex task."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19994
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _solid_frame(s, (20, 20, 20)))
    pilot = app.state.pilot
    try:
        # Active Codex task + NO active Freefall task -> Freefall confirm MUST NOT blame Codex!
        t_codex = pilot.ledger.create_task("写代码", agent="codex", mode="read-only", state="active")
        await pilot.brain._handle_confirm_request({"confirm_id": "cfm_ambig", "cmd_id": "c1", "summary": "click 10 20"})
        c_rec = pilot.ledger.get_confirm("cfm_ambig")
        assert c_rec is not None
        assert c_rec["local_task_id"] is None
        assert c_rec["detail"].get("task_unverified") is True
        assert c_rec["local_task_id"] != t_codex["local_id"]

        # Freefall dry-run completion maps to `previewed` + `task.previewed`
        t_ff = pilot.ledger.create_task("演示点击", agent="freefall", freefall_id=88, mode="dry-run", state="active")
        pilot.brain.control_call = AsyncMock(return_value={"outcome": "completed", "notes": ["preview ok"]})
        await pilot.brain._handle_task_updated({"task_id": 88, "state": "done", "notes": ["preview ok"]})
        ff_after = pilot.ledger.get_task(t_ff["local_id"])
        assert ff_after["state"] == "done" and ff_after["outcome"] == "previewed"
        evts = [e for e in pilot.bus.recent(10) if e.get("local_id") == t_ff["local_id"]]
        assert any(e["type"] == "task.previewed" for e in evts)
        assert not any(e["type"] == "task.completed" for e in evts)

        # Freefall drive switch failure rolls back drive_consent to False
        pilot.brain.connected = True
        pilot.brain._ws = MagicMock()
        pilot.brain._ws.send = AsyncMock(return_value=None)
        pilot.brain.control_call = AsyncMock(side_effect=RuntimeError("brain refused drive"))
        with pytest.raises(RuntimeError):
            await pilot.brain.set_mode("drive", actor="pytest")
        assert pilot.brain.drive_consent is False
        assert pilot.brain.mode == "dry-run"
    finally:
        pilot.ledger.close()


def test_c2_followup_preserves_parent_on_failure_and_deduplicates_request_id(tmp_path: Path) -> None:
    """C2: Failed follow-up does NOT mark parent answered; retrying same request_id creates only 1 child."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19993
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _solid_frame(s, (20, 20, 20)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)

        # Parent Freefall task needing input while brain is offline -> 503, parent.answer MUST stay None!
        parent = pilot.ledger.create_task("发通知", agent="freefall", freefall_id=60, mode="dry-run", state="done")
        pilot.ledger.update_task(parent["local_id"], outcome="needs_input", question="发给谁？")
        pilot.brain.connected = False

        r_fail = client.post(
            f"/api/v1/tasks/{parent['local_id']}/answer",
            json={"answer": "发给李老师", "request_id": "req-dup-1"},
        )
        assert r_fail.status_code == 503
        assert pilot.ledger.get_task(parent["local_id"])["answer"] is None

        # Brain comes back -> first submit succeeds, second submit with SAME request_id returns SAME child!
        pilot.brain.connected = True
        pilot.brain.control_call = AsyncMock(return_value={"task_id": 61, "state": "active"})
        r1 = client.post(
            f"/api/v1/tasks/{parent['local_id']}/answer",
            json={"answer": "发给李老师", "request_id": "req-dup-1"},
        )
        assert r1.status_code == 200
        child_id_1 = r1.json()["new_local_id"]
        assert pilot.ledger.get_task(parent["local_id"])["answer"] == "发给李老师"

        r2 = client.post(
            f"/api/v1/tasks/{parent['local_id']}/answer",
            json={"answer": "发给李老师", "request_id": "req-dup-1"},
        )
        assert r2.status_code == 200
        assert r2.json()["new_local_id"] == child_id_1
        assert pilot.brain.control_call.await_count == 1


def test_c2_double_tap_exact_target_and_paused_viewport_guard(tmp_path: Path) -> None:
    """C2: Single `double` input request clicks twice at the exact same target; paused viewport blocks taps."""
    cfg, cfg_path = load_or_create_config(tmp_path / "config.json")
    cfg.data_dir = str(tmp_path)
    cfg.brain_port = 19992
    cfg.keep_awake_on_active = False

    app = create_app(cfg, cfg_path, spawn_brain=False, capture_fn=lambda s: _solid_frame(s, (30, 30, 30)))
    with TestClient(app) as client:
        pilot = app.state.pilot
        _pair(client)
        pilot.brain._latest_frame = _solid_frame(5, (30, 30, 30))
        pilot.executor.injector.click = MagicMock()
        pilot.executor.injector.click_here = MagicMock()
        pilot.executor.injector.move_rel = MagicMock()

        # Atomic double-tap at (0.5, 0.25) -> 1 injector.click(..., "left", 2) at exact target
        r_dbl = client.post("/api/v1/input", json={"action": "double", "nx": 0.5, "ny": 0.25})
        assert r_dbl.status_code == 200
        pilot.executor.injector.click.assert_called_once()
        x, y, btn, clicks = pilot.executor.injector.click.call_args.args
        assert pytest.approx(x, abs=1.0) == 799.5
        assert pytest.approx(y, abs=1.0) == 249.75
        assert btn == "left" and clicks == 2
        pilot.executor.injector.click_here.assert_not_called()

        # Single tap, long press (right_click), and independent trackpad actions continue working
        assert client.post("/api/v1/input", json={"action": "click", "nx": 0.1, "ny": 0.1}).status_code == 200
        assert client.post("/api/v1/input", json={"action": "right_click", "nx": 0.1, "ny": 0.1}).status_code == 200
        assert client.post("/api/v1/input", json={"action": "move_rel", "dx": 12, "dy": -8}).status_code == 200
        assert client.post("/api/v1/input", json={"action": "double_here"}).status_code == 200
        pilot.executor.injector.move_rel.assert_called_once_with(12, -8)
        pilot.executor.injector.click_here.assert_called_once_with("left", 2)

        # B2/C2: When locked window viewport is paused, direct screen taps return 409 (never hit wrong screen)
        pilot.brain.viewport_status = "paused_unavailable"
        pilot.brain.viewport_error = "选定窗口已最小化或关闭"
        r_paused = client.post("/api/v1/input", json={"action": "double", "nx": 0.5, "ny": 0.5})
        assert r_paused.status_code == 409


def test_c1_c2_web_app_js_contract_and_confirm_focus_preservation() -> None:
    """Verify Web app.js syntax, all C1 outcome labels, and confirm-card focus preservation across ticks/SSE."""
    import shutil
    import subprocess

    repo_root = Path(__file__).resolve().parent.parent
    app_js = repo_root / "pilot" / "web" / "app.js"
    src = app_js.read_text(encoding="utf-8")

    # Ensure Web JS defaults screenshot OFF and supports all C1 outcomes
    assert "stagedAttachment: null" in src
    for token in (
        "copied", "sent_unconfirmed", "launch_requested", "previewed",
        "needs_input", "completed", "stopped", "error", "stale_unknown",
        "已结束（待核实）",
    ):
        assert token in src, f"Missing C1 mapping in web/app.js: {token}"

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    # 1) Syntax check
    chk = subprocess.run([node, "--check", str(app_js)], capture_output=True, text=True)
    assert chk.returncode == 0, chk.stderr

    # 2) Behavioral test executing the ACTUAL outcomeLabel, updateConfirmTimersOnly, and renderLiveStack
    # extracted directly from pilot/web/app.js against a lightweight DOM double.
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");
const mOut = src.match(/function outcomeLabel\(t\) \{[\s\S]*?\n  \}/);
const mUpd = src.match(/function updateConfirmTimersOnly\(\) \{[\s\S]*?\n  \}/);
const mRen = src.match(/function renderLiveStack\(force = false\) \{[\s\S]*?\n  \}/);
if (!mOut || !mUpd || !mRen) throw new Error("Required functions not found in app.js");

let innerHtmlWrites = 0;
let lastHtml = "";
const timerEl = { textContent: "剩余 60s" };
const pinInput = { value: "4321", focused: true };
const ansInput = { value: "选第二个", focused: false };
const stackEl = {
  set innerHTML(v) { innerHtmlWrites += 1; lastHtml = v; },
  get innerHTML() { return lastHtml; },
  querySelectorAll() { return []; },
};
const state = {
  status: { estop_locked: false, pin_configured: true },
  confirms: [{ confirm_id: "cfm_1", status: "pending", expires_at: Date.now() / 1000 + 60, summary: "click 10 20", kind: "freefall", local_task_id: null }],
  tasks: [{ local_id: 1, source: "pilot", agent: "codex", state: "done", outcome: "needs_input", question: "选哪个？", text: "测试", answer: null }],
  liveStackSig: "",
};
const ctx = {
  state,
  Date,
  Math,
  JSON,
  Boolean,
  CSS: { escape: (s) => String(s) },
  esc: (s) => String(s ?? ""),
  $: (id) => (id === "liveStack" ? stackEl : null),
  document: {
    querySelector: (sel) => (sel.includes("cfm_1") ? timerEl : null),
  },
  api: async () => ({ ok: true, data: {} }),
  toast: () => {},
  refreshAll: async () => {},
  newReqId: () => "req_1",
};
vm.createContext(ctx);
vm.runInContext(`${mOut[0]}\n${mUpd[0]}\n${mRen[0]}`, ctx);

const expected = [
  [{ state: "done", outcome: "copied" }, "已复制，尚未发送"],
  [{ state: "done", outcome: "sent_unconfirmed" }, "已尝试发送，等待核实"],
  [{ state: "done", outcome: "launch_requested" }, "已请求打开，请查看电脑"],
  [{ state: "done", outcome: "previewed" }, "已演练，未操作电脑"],
  [{ state: "done", outcome: "needs_input" }, "等待你回答"],
  [{ state: "done", outcome: "completed" }, "已收到回复"],
  [{ state: "failed", outcome: "error" }, "执行失败"],
  [{ state: "stopped", outcome: "stopped" }, "任务已停止"],
  [{ state: "stale_unknown", outcome: null }, "状态未知，请核查"],
  [{ state: "done", outcome: null }, "已结束（待核实）"],
];
for (const [task, want] of expected) {
  const got = ctx.outcomeLabel(task);
  if (got !== want) throw new Error(`outcomeLabel mismatch for ${JSON.stringify(task)}: got ${got}, want ${want}`);
}

ctx.renderLiveStack();
if (innerHtmlWrites !== 1) throw new Error("Expected initial innerHTML render");
if (!lastHtml.includes("归属待核对")) throw new Error("Missing unverified confirm attribution");
// 3 timer ticks via updateConfirmTimersOnly
for (let i = 0; i < 3; i++) {
  state.confirms[0].expires_at -= 1;
  ctx.updateConfirmTimersOnly();
}
// 1 unrelated SSE refresh (unrelated completed task arrives)
state.tasks.push({ local_id: 2, source: "pilot", agent: "codex", state: "done", outcome: "completed", text: "other", answer: null });
ctx.renderLiveStack();
if (innerHtmlWrites !== 1) throw new Error(`Expected 0 DOM rebuilds across ticks+SSE, got ${innerHtmlWrites - 1}`);
if (pinInput.value !== "4321" || !pinInput.focused || ansInput.value !== "选第二个") {
  throw new Error("Input focus/value lost");
}
if (!timerEl.textContent.startsWith("剩余 ")) throw new Error(`Unexpected timer text: ${timerEl.textContent}`);
console.log("WEB_C1_C2_OK");
"""
    res = subprocess.run([node, "-e", harness, str(app_js)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr + res.stdout
    assert "WEB_C1_C2_OK" in res.stdout
