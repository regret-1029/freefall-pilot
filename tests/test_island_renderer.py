"""Tests for the original MIT obsidian liquid-glass Dynamic Island renderer & Lume filtering."""

from __future__ import annotations

import time

from pilot.island import (
    DesktopIslandController,
    IslandRect,
    is_lume_island_window_candidate,
)
from pilot.island_renderer import (
    IslandRenderer,
    SpringValue,
    resolve_accent_rgb,
    resolve_tool_kind,
    rgba_to_premultiplied_bgra,
)


def test_spring_value_converges_cleanly() -> None:
    sp = SpringValue(value=120.0, stiffness=280.0, damping=24.0)
    for _ in range(90):
        sp.step(300.0, 1.0 / 60.0)
    assert abs(sp.value - 300.0) < 0.2
    assert abs(sp.velocity) < 0.5


def test_island_renderer_produces_premultiplied_bgra_across_all_phases() -> None:
    renderer = IslandRenderer()
    cases = [
        ("listening", "正在听写…", "Gemini", "Gemini"),
        ("switching", "已切换 → Gemini", "谷歌桌面端", "Gemini"),
        ("running", "Codex · 执行中 #12", "本次使用 gpt-5.4", "Codex"),
        ("confirm", "需要手机确认", "高风险操作待批准", "Freefall"),
        ("estop", "急停锁定", "已阻止本机输入", ""),
        ("done", "Codex · 已完成 #12", "", "Codex"),
        ("failed", "DeepSeek · 执行失败 #9", "", "DeepSeek"),
        ("ready", "掌舵灵动岛已开启", "Lume 贴边联动 · 投屏自动隐身", ""),
    ]
    for phase, title, sub, tool in cases:
        for scale in (1.0, 1.5):
            pw, ph = renderer.measure_target_size(phase=phase, title=title, subtitle=sub, scale=scale)
            assert pw >= 160 and ph >= 32
            img, pad = renderer.render_frame(
                phase=phase,
                title=title,
                subtitle=sub,
                tool_name=tool,
                pill_w=pw,
                pill_h=ph,
                scale=scale,
                t=1.25,
                alpha_factor=0.95,
            )
            assert pad >= 12
            assert img.mode == "RGBA"
            assert img.width > pw and img.height > ph
            # Soft ambient drop-shadow must create semi-transparent pixels in outer margin
            top_left_a = img.getpixel((0, 0))[3]
            center_a = img.getpixel((img.width // 2, img.height // 2))[3]
            assert top_left_a == 0
            assert center_a >= 180
            bgra = rgba_to_premultiplied_bgra(img)
            assert len(bgra) == img.width * img.height * 4


def test_tool_accent_and_emblem_mapping() -> None:
    assert resolve_tool_kind("running", "Gemini") == "gemini"
    assert resolve_tool_kind("running", "Codex") == "codex"
    assert resolve_tool_kind("listening", "Codex") == "mic"
    assert resolve_tool_kind("estop", "Codex") == "estop"
    assert resolve_accent_rgb("estop", "Codex") == (239, 68, 68)
    assert resolve_accent_rgb("confirm", "Codex") == (245, 158, 11)
    assert resolve_accent_rgb("running", "Gemini") == (96, 165, 250)


def test_lume_candidate_filter_ignores_widgets_and_matches_center_island() -> None:
    # Real top-center Lume island (even when auto-hidden near top edge)
    assert is_lume_island_window_candidate(
        proc_name="lumeshell.exe",
        title="Lume",
        rect=IslandRect(1172, -43, 1388, 11),
        screen_w=2560,
    )
    # Expanded center Lume island
    assert is_lume_island_window_candidate(
        proc_name="lumeshell.exe",
        title="Lume",
        rect=IslandRect(1080, 10, 1480, 74),
        screen_w=2560,
    )
    # Must EXCLUDE Lume Calendar, Dock, Liquid Glass, Clock widgets
    assert not is_lume_island_window_candidate(
        proc_name="lumeshell.exe",
        title="Lume Calendar",
        rect=IslandRect(19, 0, 582, 267),
        screen_w=2560,
    )
    assert not is_lume_island_window_candidate(
        proc_name="lumeshell.exe",
        title="Lume Liquid Glass",
        rect=IslandRect(788, 0, 1742, 490),
        screen_w=2560,
    )
    assert not is_lume_island_window_candidate(
        proc_name="lumeshell.exe",
        title="Lume Dock",
        rect=IslandRect(887, 1495, 1672, 1590),
        screen_w=2560,
    )


def test_island_welcome_and_fullscreen_safety_override() -> None:
    ctrl = DesktopIslandController(enabled=False, follow_lume=True)
    snap = ctrl.configure(enabled=True)
    assert snap["enabled"] is True
    assert snap["phase"] == "ready"
    assert snap["visible"] is True
    assert snap["renderer"] == "win32_layered_60fps"

    # Fullscreen video hides normal tasks, but NEVER hides E-Stop or Approval!
    ctrl.on_event("task.running", {"agent": "Codex", "local_id": 7})
    with ctrl._lock:
        ctrl._fullscreen_hidden = True
    assert ctrl.snapshot()["visible"] is False

    ctrl.on_event("confirm.required", {})
    assert ctrl.snapshot()["visible"] is True
    ctrl.on_event("stop.result", {"stop_status": "confirmed"})
    assert ctrl.snapshot()["visible"] is True

    # Preview activates immediately and cancels cleanly on real event
    ctrl.on_event("control.resumed", {})
    with ctrl._lock:
        ctrl._fullscreen_hidden = False
    ctrl.trigger_preview()
    time.sleep(0.15)
    assert ctrl.snapshot()["phase"] == "listening"
    ctrl.on_event("control.resumed", {})
    assert ctrl.snapshot()["phase"] == "idle"
