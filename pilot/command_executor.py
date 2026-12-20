"""Generation-fenced Freefall wire command executor (dry-run vs live drive mode)."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .win32_injector import KillSwitch, WinInputInjector
from .win32_screen import CapturedFrame, frame_px_to_screen
from .wire_commands import parse_wire_command

logger = logging.getLogger("pilot.win_input")

TYPE_GAP_S = 0.015
MAX_TYPE_CHARS = 1000


class CommandExecutor:
    """Executes Freefall wire commands in dry-run (log-only) or live (drive) mode."""

    def __init__(
        self,
        *,
        injector: WinInputInjector | None = None,
        killswitch: KillSwitch | None = None,
        stop_gate: Any | None = None,
        live_check: Callable[[], bool] | None = None,
        open_app_callback: Callable[[str], tuple[bool, str]] | None = None,
    ) -> None:
        self.injector = injector or WinInputInjector()
        self.stop_gate = stop_gate
        self.killswitch = (
            killswitch
            or (getattr(stop_gate, "killswitch", None) if stop_gate is not None else None)
            or KillSwitch()
        )
        self.live_check = live_check
        self.open_app_callback = open_app_callback

    def _snapshot_gen(self) -> int | None:
        if self.stop_gate is not None:
            try:
                return int(self.stop_gate.snapshot())
            except Exception:
                return None
        return self.killswitch.snapshot()

    def _is_valid(self, gen: int) -> bool:
        if self.stop_gate is not None:
            return bool(self.stop_gate.is_valid(gen))
        return self.killswitch.is_valid(gen)

    def _run_if_valid(self, gen: int, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[bool, Any]:
        if self.stop_gate is not None:
            return self.stop_gate.run_if_valid(gen, fn, *args, **kwargs)
        return self.killswitch.run_if_valid(gen, fn, *args, **kwargs)

    def _can_commit_live(self, gen: int) -> bool:
        if not self._is_valid(gen):
            return False
        if self.live_check is not None and not self.live_check():
            return False
        return True

    def _commit_live_sync(self, gen: int, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[bool, Any]:
        def _guarded() -> Any:
            if self.live_check is not None and not self.live_check():
                raise PermissionError("live execution revoked (mode downgraded)")
            return fn(*args, **kwargs)

        return self._run_if_valid(gen, _guarded)

    def release_all(self) -> list[str]:
        return self.injector.release_all()

    async def execute_wire_item(
        self,
        item: dict[str, Any],
        frame: CapturedFrame | None,
        *,
        live: bool,
        generation: int | None = None,
    ) -> dict[str, Any]:
        """Execute a single `computer.commands` item and return a `computer.command.results` dict."""
        cmd_id = str(item.get("cmd_id") or "")
        line = str(item.get("line") or "")
        at = time.monotonic()

        gen = generation if generation is not None else self._snapshot_gen()
        if gen is None or not self._is_valid(gen):
            return {"cmd_id": cmd_id, "ok": False, "error": "stopped by emergency stop", "at": at}

        try:
            parsed = parse_wire_command(line)
        except Exception as exc:
            return {"cmd_id": cmd_id, "ok": False, "error": f"parse_error: {exc}", "at": at}

        # Non-mutating verbs succeed in every mode without injecting OS events.
        if parsed.verb in ("say", "done", "note", "task", "inspect", "highlight", "point", "circle", "arrow", "ink"):
            return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}

        if parsed.verb == "wait":
            ms = int(parsed.args.get("ms", 250))
            end = time.monotonic() + (ms / 1000.0)
            while time.monotonic() < end:
                if not self._is_valid(gen):
                    return {"cmd_id": cmd_id, "ok": False, "error": "stopped during wait", "at": time.monotonic()}
                await asyncio.sleep(min(0.05, max(0.0, end - time.monotonic())))
            return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}

        # Dry-run or guide mode NEVER touches OS input or launches apps.
        if not live:
            logger.info("[dry-run] planned command: %s", line)
            return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}

        # Live execution (drive mode only — every OS action atomically generation-fenced!)
        async def _commit(fn: Callable[..., Any], *args: Any) -> Any:
            ok_run, val = await asyncio.to_thread(self._commit_live_sync, gen, fn, *args)
            if not ok_run:
                raise RuntimeError("stopped or generation expired")
            return val

        try:
            if parsed.verb == "open":
                app_name = str(parsed.args.get("text", "")).strip()
                ok, detail = await _commit(self._open_app, app_name)
                if not ok:
                    return {"cmd_id": cmd_id, "ok": False, "error": f"open_not_found: {detail}", "at": time.monotonic()}
                return {
                    "cmd_id": cmd_id,
                    "ok": True,
                    "at": time.monotonic(),
                    "observed": {"opened_app": detail[:256]},
                }

            if parsed.verb == "copy":
                return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}

            if parsed.verb in ("move", "click", "double", "drag", "scroll") and frame is None:
                return {"cmd_id": cmd_id, "ok": False, "error": "no frame geometry for coordinate mapping", "at": at}

            if parsed.verb == "move":
                gx, gy = frame_px_to_screen(parsed.args["x"], parsed.args["y"], frame)  # type: ignore[arg-type]
                await _commit(self.injector.move, gx, gy)
            elif parsed.verb == "click":
                gx, gy = frame_px_to_screen(parsed.args["x"], parsed.args["y"], frame)  # type: ignore[arg-type]
                await _commit(self.injector.click, gx, gy, parsed.args["button"], parsed.args["count"])
            elif parsed.verb == "double":
                gx, gy = frame_px_to_screen(parsed.args["x"], parsed.args["y"], frame)  # type: ignore[arg-type]
                await _commit(self.injector.click, gx, gy, "left", 2)
            elif parsed.verb == "drag":
                x1, y1 = frame_px_to_screen(parsed.args["x1"], parsed.args["y1"], frame)  # type: ignore[arg-type]
                x2, y2 = frame_px_to_screen(parsed.args["x2"], parsed.args["y2"], frame)  # type: ignore[arg-type]
                await self._do_drag(x1, y1, x2, y2, gen=gen)
            elif parsed.verb == "scroll":
                gx, gy = frame_px_to_screen(parsed.args["x"], parsed.args["y"], frame)  # type: ignore[arg-type]
                await _commit(self.injector.scroll, gx, gy, parsed.args["dx"], parsed.args["dy"])
            elif parsed.verb == "type":
                text = str(parsed.args.get("text", ""))
                if len(text) > MAX_TYPE_CHARS:
                    return {
                        "cmd_id": cmd_id,
                        "ok": False,
                        "error": f"type of {len(text)} characters exceeds limit {MAX_TYPE_CHARS}",
                        "at": time.monotonic(),
                    }
                for ch in text:
                    if not self._can_commit_live(gen):
                        self.injector.release_all()
                        return {"cmd_id": cmd_id, "ok": False, "error": "stopped during type", "at": time.monotonic()}
                    ok_ch, _ = await asyncio.to_thread(self._commit_live_sync, gen, self.injector.type_unicode_char, ch)
                    if not ok_ch:
                        self.injector.release_all()
                        return {"cmd_id": cmd_id, "ok": False, "error": "stopped during type", "at": time.monotonic()}
                    await asyncio.sleep(TYPE_GAP_S)
            elif parsed.verb == "press":
                await _commit(self.injector.press_combo, parsed.args["keys"])
            elif parsed.verb == "hold":
                k = parsed.args["key"]
                if k == "mouse":
                    pos = self.injector.held.mouse_down_pos or (0.0, 0.0)
                    await _commit(self.injector.mouse_down, pos[0], pos[1], "left")
                else:
                    await _commit(self.injector.key_down, k)
            elif parsed.verb == "release":
                k = parsed.args["key"]
                if k == "all":
                    await asyncio.to_thread(self.injector.release_all)
                elif k == "mouse":
                    pos = self.injector.held.mouse_down_pos or (0.0, 0.0)
                    await _commit(self.injector.mouse_up, pos[0], pos[1], "left")
                else:
                    await _commit(self.injector.key_up, k)
            else:
                return {"cmd_id": cmd_id, "ok": False, "error": f"unhandled verb: {parsed.verb}", "at": time.monotonic()}

            return {"cmd_id": cmd_id, "ok": True, "at": time.monotonic()}
        except Exception as exc:
            self.injector.release_all()
            return {"cmd_id": cmd_id, "ok": False, "error": str(exc), "at": time.monotonic()}

    async def _do_drag(self, x1: float, y1: float, x2: float, y2: float, steps: int = 12, *, gen: int) -> None:
        ok_down, _ = await asyncio.to_thread(self._commit_live_sync, gen, self.injector.mouse_down, x1, y1, "left")
        if not ok_down:
            raise RuntimeError("stopped before drag")
        aborted = False
        try:
            for i in range(1, steps + 1):
                if not self._can_commit_live(gen):
                    aborted = True
                    raise RuntimeError("stopped during drag")
                t = i / steps
                ok_step, _ = await asyncio.to_thread(
                    self._commit_live_sync, gen, self.injector.move, x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
                )
                if not ok_step:
                    aborted = True
                    raise RuntimeError("stopped during drag")
                await asyncio.sleep(0.015)
        except Exception:
            aborted = True
            raise
        finally:
            if aborted or not self._can_commit_live(gen):
                # Release IN PLACE without moving cursor to (x2, y2)!
                await asyncio.to_thread(self.injector.release_all)
            else:
                ok_up, _ = await asyncio.to_thread(self._commit_live_sync, gen, self.injector.mouse_up, x2, y2, "left")
                if not ok_up:
                    await asyncio.to_thread(self.injector.release_all)

    def _open_app(self, app_name: str) -> tuple[bool, str]:
        if not app_name:
            return False, "empty app name"
        if self.open_app_callback:
            ok, msg = self.open_app_callback(app_name)
            if ok:
                return True, msg
        if sys.platform != "win32":
            return False, "non-windows"
        well_known = {
            "notepad": "notepad.exe",
            "记事本": "notepad.exe",
            "calculator": "calc.exe",
            "计算器": "calc.exe",
            "explorer": "explorer.exe",
            "文件资源管理器": "explorer.exe",
            "paint": "mspaint.exe",
            "画图": "mspaint.exe",
            "cmd": "cmd.exe",
            "powershell": "powershell.exe",
            "edge": "msedge.exe",
            "chrome": "chrome.exe",
        }
        target = well_known.get(app_name.lower())
        if target:
            subprocess.Popen([target], close_fds=True)
            return True, app_name
        p = Path(app_name)
        if p.exists():
            os.startfile(str(p))  # type: ignore[attr-defined]
            return True, p.name
        return False, f"app '{app_name}' not found"
