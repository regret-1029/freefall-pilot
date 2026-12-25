"""Tests for v0.9.4 Low-Latency Streaming, DirectInput Game Reflexes, Raw 3D Mouse & Jarvis Full PC Control."""

from __future__ import annotations

from typing import Any

import pytest

from pilot.game_actions import execute_input_macro, normalize_key_name, parse_fast_reflex_action
from pilot.jarvis import JARVIS_NUM_CTX, JARVIS_TOOLS_SCHEMA
from pilot.stop_gate import ControlLockedError, StopGate
from pilot.win32_injector import KEYEVENTF_SCANCODE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_MOVE, WinInputInjector


class _MockInjector(WinInputInjector):
    def __init__(self) -> None:
        super().__init__()
        self.sent_batches: list[list[Any]] = []
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def _send(self, items: list[Any]) -> None:
        self.sent_batches.append(list(items))

    def move_rel_raw(self, dx: int, dy: int, **kw: Any) -> None:
        self.calls.append(("move_rel_raw", (dx, dy)))
        super().move_rel_raw(dx, dy, steps=1, duration_s=0.0)


def test_parse_fast_reflex_actions_covers_game_and_pc_controls() -> None:
    # 1. Movement & timed sprint
    r1 = parse_fast_reflex_action("往前走2秒")
    assert r1 is not None
    assert r1["steps"][0]["op"] == "key_hold"
    assert r1["steps"][0]["keys"] == ["w"]
    assert r1["steps"][0]["duration_s"] == pytest.approx(2.0)

    r2 = parse_fast_reflex_action("冲刺三秒")
    assert r2 is not None
    assert r2["steps"][0]["keys"] == ["shift", "w"]
    assert r2["steps"][0]["duration_s"] == pytest.approx(3.0)

    r_cont = parse_fast_reflex_action("一直往前走")
    assert r_cont is not None
    assert r_cont["steps"][0]["op"] == "key_down"

    # 2. Instant stop/release
    r_stop = parse_fast_reflex_action("停下")
    assert r_stop is not None and r_stop["steps"][0]["op"] == "release_all"

    # 3. Game key taps & repeats
    r_jump = parse_fast_reflex_action("跳一下")
    assert r_jump is not None and r_jump["steps"][0]["key"] == "space"
    r_rapid = parse_fast_reflex_action("连按3次F")
    assert r_rapid is not None and r_rapid["steps"][0]["key"] == "f" and r_rapid["steps"][0]["count"] == 3
    r_combo = parse_fast_reflex_action("按Ctrl+S")
    assert r_combo is not None and r_combo["steps"][0]["keys"] == ["ctrl", "s"]

    # 4. 3D camera raw turning & mouse attacks
    r_turn = parse_fast_reflex_action("视角往右转")
    assert r_turn is not None and r_turn["steps"][0]["op"] == "mouse_move_raw" and r_turn["steps"][0]["dx"] > 0
    r_turn180 = parse_fast_reflex_action("转身")
    assert r_turn180 is not None and r_turn180["steps"][0]["dx"] >= 800
    r_fire = parse_fast_reflex_action("连点5下左键")
    assert r_fire is not None and r_fire["steps"][0]["op"] == "mouse_click" and r_fire["steps"][0]["count"] == 5

    # 5. Non-reflex conversational prompts MUST return None (go to Jarvis LLM!)
    assert parse_fast_reflex_action("你觉得我这个架构方案有什么漏洞") is None
    assert parse_fast_reflex_action("帮我看看屏幕上右上角的设置按钮点一下") is None


def test_directinput_scancode_raw_mouse_and_stopgate_macro_abort() -> None:
    inj = _MockInjector()
    gate = StopGate()
    gen = gate.snapshot()

    # Raw relative mouse MUST NOT set MOUSEEVENTF_ABSOLUTE (essential for 3D games!)
    inj.move_rel_raw(120, -40)
    assert inj.sent_batches
    mi = inj.sent_batches[-1][0].mi
    assert mi.dwFlags == MOUSEEVENTF_MOVE
    assert (mi.dwFlags & MOUSEEVENTF_ABSOLUTE) == 0
    assert mi.dx == 120 and mi.dy == -40

    # Game key_tap executes with hardware scan code flag when scan code exists
    res = execute_input_macro(
        [
            {"op": "key_tap", "key": "space", "hold_ms": 25, "game_scancode": True},
            {"op": "mouse_move_raw", "dx": 200, "dy": 0, "duration_s": 0.01},
        ],
        injector=inj,
        stop_gate=gate,
        generation=gen,
    )
    assert res["ok"] is True
    assert res["executed"] == 2
    assert inj.held.keys == []

    # Tripping E-Stop MUST abort macro and release all held keys
    gate.trip()
    with pytest.raises(ControlLockedError):
        execute_input_macro(
            [{"op": "key_hold", "key": "w", "duration_s": 1.0}],
            injector=inj,
            stop_gate=gate,
            generation=gen,
        )
    assert inj.held.keys == []


def test_jarvis_schema_includes_full_pc_and_game_tools_and_fixed_vram_ctx() -> None:
    tool_names = {t["function"]["name"] for t in JARVIS_TOOLS_SCHEMA}
    assert "game_and_input_macro" in tool_names
    assert "vision_click_or_operate" in tool_names
    assert "run_pc_shell_command" in tool_names
    assert JARVIS_NUM_CTX == 4096
    assert normalize_key_name("空格键") == "space"
    assert normalize_key_name("跳") == "space"
    assert normalize_key_name("左Shift") == "lshift"
