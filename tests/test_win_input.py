"""Unit tests for Freefall wire command parser, coordinate mapping, capture, and dry-run/killswitch."""

from __future__ import annotations

import pytest

from pilot.win_input import (
    CapturedFrame,
    CommandExecutor,
    KillSwitch,
    capture_screen_jpeg,
    frame_px_to_screen,
    normalize_virtual_screen,
    parse_wire_command,
)


class _SpyInjector:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.released = 0

    def move(self, x, y): self.calls.append(("move", x, y))
    def click(self, x, y, btn="left", count=1): self.calls.append(("click", x, y, btn, count))
    def scroll(self, x, y, dx, dy): self.calls.append(("scroll", x, y, dx, dy))
    def press_combo(self, keys): self.calls.append(("press", tuple(keys)))
    def type_unicode_char(self, ch): self.calls.append(("char", ch))
    def key_down(self, k): self.calls.append(("key_down", k))
    def key_up(self, k): self.calls.append(("key_up", k))
    def mouse_down(self, x, y, b="left"): self.calls.append(("mouse_down", x, y, b))
    def mouse_up(self, x, y, b="left"): self.calls.append(("mouse_up", x, y, b))
    def release_all(self):
        self.released += 1
        return ["ctrl"]


def test_parse_canonical_wire_commands() -> None:
    assert parse_wire_command("click 640 400 right x2").args == {"x": 640, "y": 400, "button": "right", "count": 2}
    assert parse_wire_command("double 100 200").args == {"x": 100, "y": 200}
    assert parse_wire_command("drag 10 20 300 400").args == {"x1": 10, "y1": 20, "x2": 300, "y2": 400}
    assert parse_wire_command("scroll 500 500 0 -5").args == {"x": 500, "y": 500, "dx": 0, "dy": -5}
    assert parse_wire_command('type "hello \\"world\\"\\n中文"').args == {"text": 'hello "world"\n中文'}
    assert parse_wire_command("press ctrl+shift+s").args == {"keys": ["ctrl", "shift", "s"]}
    assert parse_wire_command('open "记事本"').args == {"text": "记事本"}
    assert parse_wire_command("wait 500").args == {"ms": 500}


def test_coordinate_mapping() -> None:
    frame = CapturedFrame(
        seq=1, ts=1.0, jpeg=b"x", width=1280, height=800,
        display_id=1, screen_left=0, screen_top=0, screen_width=2560, screen_height=1600,
    )
    gx, gy = frame_px_to_screen(640, 400, frame)
    assert 1280.0 <= gx <= 1282.0
    assert 800.0 <= gy <= 802.0
    nx, ny = normalize_virtual_screen(2559, 1599, 0, 0, 2560, 1600)
    assert nx == 65535 and ny == 65535


@pytest.mark.asyncio
async def test_executor_dry_run_never_injects_and_killswitch_halts() -> None:
    spy = _SpyInjector()
    ks = KillSwitch()
    ex = CommandExecutor(injector=spy, killswitch=ks)  # type: ignore[arg-type]
    frame = CapturedFrame(1, 1.0, b"x", 1280, 800, 1, 0, 0, 2560, 1600)

    # Dry-run must NEVER call injector
    r1 = await ex.execute_wire_item({"cmd_id": "c_1", "line": "click 100 100 left"}, frame, live=False)
    assert r1["ok"] is True
    assert spy.calls == []

    # Live mode calls injector
    r2 = await ex.execute_wire_item({"cmd_id": "c_2", "line": "click 100 100 left"}, frame, live=True)
    assert r2["ok"] is True
    assert len(spy.calls) == 1 and spy.calls[0][0] == "click"

    # Tripped KillSwitch refuses immediately
    ks.trip()
    r3 = await ex.execute_wire_item({"cmd_id": "c_3", "line": 'type "abc"'}, frame, live=True)
    assert r3["ok"] is False
    assert "emergency stop" in r3["error"]


def test_real_windows_screen_capture() -> None:
    frame = capture_screen_jpeg(1, max_edge=640, jpeg_quality=50)
    assert frame.jpeg.startswith(b"\xff\xd8")
    assert len(frame.jpeg) > 500
    assert frame.width <= 640 and frame.height <= 640
