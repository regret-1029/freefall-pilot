"""Tests for the Apple-grade interactive Dynamic Island renderer, dual-pill split, and controller."""

from __future__ import annotations

import time

from pilot.island import (
    DesktopIslandController,
    IslandRect,
    compute_island_position,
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
    sp = SpringValue(value=120.0, stiffness=300.0, damping=24.0)
    for _ in range(90):
        sp.step(394.0, 1.0 / 60.0)
    assert abs(sp.value - 394.0) < 0.25
    assert abs(sp.velocity) < 0.5


def test_island_renderer_compact_split_and_expanded_interactive_cards() -> None:
    renderer = IslandRenderer()
    quick = [("codex", "Codex", True), ("gemini", "Gemini", False), ("dsh", "DeepSeek", False), ("doubao", "豆包", False)]

    # 1. Resting compact Apple mini-pill
    rw, rh = renderer.measure_target_size(phase="idle", title="掌舵", subtitle="", scale=1.5, expanded=False)
    r_idle = renderer.render_frame(
        phase="idle", title="掌舵", subtitle="", tool_name="",
        pill_w=rw, pill_h=rh, scale=1.5, t=1.0,
    )
    assert r_idle.image.mode == "RGBA"
    assert r_idle.split_rect is None
    assert r_idle.image.getpixel((0, 0))[3] == 0
    assert r_idle.image.getpixel((r_idle.image.width // 2, r_idle.image.height // 2))[3] >= 220
    assert len(rgba_to_premultiplied_bgra(r_idle.image)) == r_idle.image.width * r_idle.image.height * 4

    # 2. Compact active pill with authentic Apple dual-activity split bubble
    cw, ch = renderer.measure_target_size(phase="running", title="Codex · 执行中 #18", subtitle="本次使用 gpt-5.4", scale=1.5, expanded=False)
    r_split = renderer.render_frame(
        phase="running", title="Codex · 执行中 #18", subtitle="本次使用 gpt-5.4", tool_name="Codex",
        pill_w=cw, pill_h=ch, scale=1.5, t=2.5,
        split_ratio=1.0, secondary_kind="stream", elapsed_s=19.0,
    )
    assert r_split.split_rect is not None
    assert r_split.split_rect[0] > r_split.main_rect[2]

    # 3. Expanded interactive Live Activity cards return real clickable ButtonHitRects
    for phase, title, sub, expected_actions in (
        ("idle", "掌舵", "", {"select_agent:codex", "select_agent:gemini", "toggle_voice", "open_desktop", "estop"}),
        ("running", "Codex · 执行中 #18", "本次使用 gpt-5.4", {"open_desktop", "estop"}),
        ("confirm", "需要手机确认", "高风险操作待批准", {"approve_confirm", "reject_confirm", "open_desktop"}),
        ("estop", "急停锁定", "已阻止本机输入", {"resume", "open_desktop"}),
    ):
        ew, eh = renderer.measure_target_size(
            phase=phase, title=title, subtitle=sub, scale=1.5, expanded=True, quick_agents_count=len(quick)
        )
        res = renderer.render_frame(
            phase=phase, title=title, subtitle=sub, tool_name="Codex",
            pill_w=ew, pill_h=eh, scale=1.5, t=1.6,
            expand_ratio=1.0, elapsed_s=24.0, confirm_countdown_s=45,
            device_name="TEST-PC", available_ai_count=4, quick_agents=quick,
            hovered_action="open_desktop",
        )
        assert res.split_rect is None
        got_actions = {b.action for b in res.buttons}
        assert expected_actions.issubset(got_actions), f"Missing buttons for {phase}: {expected_actions - got_actions}"
        for b in res.buttons:
            assert b.x2 > b.x1 and b.y2 > b.y1
            assert b.contains((b.x1 + b.x2) // 2, (b.y1 + b.y2) // 2)


def test_tool_accent_and_emblem_mapping() -> None:
    assert resolve_tool_kind("running", "Gemini") == "gemini"
    assert resolve_tool_kind("running", "Codex") == "codex"
    assert resolve_tool_kind("listening", "Codex") == "mic"
    assert resolve_tool_kind("estop", "Codex") == "estop"
    assert resolve_tool_kind("idle", "Codex") == "sail"
    assert resolve_accent_rgb("estop", "Codex") == (239, 68, 68)
    assert resolve_accent_rgb("confirm", "Codex") == (245, 158, 11)
    assert resolve_accent_rgb("running", "Gemini") == (66, 136, 239)


def test_lume_candidate_filter_ignores_widgets_and_matches_center_island() -> None:
    assert is_lume_island_window_candidate(
        proc_name="lumeshell.exe", title="Lume", rect=IslandRect(1172, -43, 1388, 11), screen_w=2560
    )
    assert not is_lume_island_window_candidate(
        proc_name="lumeshell.exe", title="Lume Calendar", rect=IslandRect(19, 0, 582, 267), screen_w=2560
    )
    assert not is_lume_island_window_candidate(
        proc_name="lumeshell.exe", title="Lume Dock", rect=IslandRect(887, 1495, 1672, 1590), screen_w=2560
    )


def test_island_always_idle_toggle_welcome_and_fullscreen_safety_override() -> None:
    ctrl = DesktopIslandController(enabled=False, follow_lume=True, always_show_idle=True)
    snap = ctrl.configure(enabled=True)
    assert snap["enabled"] is True
    assert snap["phase"] == "ready"
    assert snap["visible"] is True
    assert snap["renderer"] == "apple_dynamic_island_60fps"

    # Idle visibility follows `always_show_idle`
    ctrl.on_event("control.resumed", {})
    assert ctrl.snapshot()["phase"] == "idle"


def test_notch_zero_edge_clipping_and_smart_lume_anchor() -> None:
    renderer = IslandRenderer()
    for style in ("notch", "pill"):
        for amb in ((20, 21, 23), (238, 244, 252)):
            w, h = renderer.measure_target_size(phase="idle", title="掌舵", subtitle="", scale=1.5, style=style)
            res = renderer.render_frame(
                phase="idle", title="掌舵", subtitle="", tool_name="",
                pill_w=w, pill_h=h, scale=1.5, t=1.0, style=style, ambient_rgb=amb,
            )
            im = res.image
            iw, ih = im.size
            assert max(im.getpixel((0, y))[3] for y in range(ih)) == 0
            assert max(im.getpixel((iw - 1, y))[3] for y in range(ih)) == 0
            assert max(im.getpixel((x, ih - 1))[3] for x in range(iw)) == 0
            if style == "notch":
                assert res.pad_top == 0
            else:
                assert max(im.getpixel((x, 0))[3] for x in range(iw)) == 0

    # Retracted Lume (bottom=7) must NOT push our notch floating into mid-air
    _, y_retracted, mode_r = compute_island_position(
        screen_w=1728, pill_w=134, lume_rect=IslandRect(781, -29, 925, 7), follow_lume=True, style="notch"
    )
    assert y_retracted == 0 and mode_r == "bezel_notch"

    # Actively extended Lume (bottom=44) docks cleanly below it
    _, y_ext, mode_e = compute_island_position(
        screen_w=1728, pill_w=134, lume_rect=IslandRect(781, 8, 925, 44), follow_lume=True, style="notch"
    )
    assert y_ext == 52 and mode_e == "lume_follow"

    ctrl = DesktopIslandController(enabled=True, style="notch")
    assert ctrl.snapshot()["style"] == "notch"
    ctrl.configure(style="pill")
    assert ctrl.snapshot()["style"] == "pill"
    assert ctrl.snapshot()["visible"] is True
    ctrl.configure(always_show_idle=False)
    assert ctrl.snapshot()["visible"] is False
    ctrl.configure(always_show_idle=True)
    assert ctrl.snapshot()["visible"] is True

    # Fullscreen video hides normal tasks, NEVER hides E-Stop or Approval!
    ctrl.on_event("task.running", {"agent": "Codex", "local_id": 7})
    with ctrl._lock:
        ctrl._fullscreen_hidden = True
    assert ctrl.snapshot()["visible"] is False

    ctrl.on_event("confirm.required", {"countdown_s": 60})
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


def test_notch_zero_edge_clipping_and_smart_lume_anchor() -> None:
    renderer = IslandRenderer()
    for style in ("notch", "pill"):
        for amb in ((20, 21, 23), (238, 244, 252)):
            w, h = renderer.measure_target_size(phase="idle", title="掌舵", subtitle="", scale=1.5, style=style)
            res = renderer.render_frame(
                phase="idle", title="掌舵", subtitle="", tool_name="",
                pill_w=w, pill_h=h, scale=1.5, t=1.0, style=style, ambient_rgb=amb,
            )
            im = res.image
            iw, ih = im.size
            assert max(im.getpixel((0, y))[3] for y in range(ih)) == 0
            assert max(im.getpixel((iw - 1, y))[3] for y in range(ih)) == 0
            assert max(im.getpixel((x, ih - 1))[3] for x in range(iw)) == 0
            if style == "notch":
                assert res.pad_top == 0
            else:
                assert max(im.getpixel((x, 0))[3] for x in range(iw)) == 0

    # Retracted Lume (bottom=7) must NOT push our notch floating into mid-air
    _, y_retracted, mode_r = compute_island_position(
        screen_w=1728, pill_w=134, lume_rect=IslandRect(781, -29, 925, 7), follow_lume=True, style="notch"
    )
    assert y_retracted == 0 and mode_r == "bezel_notch"

    # Actively extended Lume (bottom=44) docks cleanly below it
    _, y_ext, mode_e = compute_island_position(
        screen_w=1728, pill_w=134, lume_rect=IslandRect(781, 8, 925, 44), follow_lume=True, style="notch"
    )
    assert y_ext == 52 and mode_e == "lume_follow"

    ctrl = DesktopIslandController(enabled=True, style="notch")
    assert ctrl.snapshot()["style"] == "notch"
    ctrl.configure(style="pill")
    assert ctrl.snapshot()["style"] == "pill"
