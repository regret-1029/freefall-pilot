"""Thread-safe generation-fenced Emergency Stop gate shared across all pilot subsystems."""

from __future__ import annotations

import threading
from typing import Any, Callable, TypeVar

from .win_input import KillSwitch

T = TypeVar("T")


class ControlLockedError(PermissionError):
    """Raised when an operation is attempted while Emergency Stop lock is active."""


class StopGate:
    """Authoritative local stop fence with monotonic operation generation.

    Design guarantees:
      - Short critical section (`_lock`) ONLY wraps generation checks and OS-injection commit points;
        network I/O, window polling, and sleeps NEVER hold `_lock`.
      - `trip()` sets `_stopped = True`, increments `_generation`, and trips `KillSwitch` atomically.
      - Any older thread holding a pre-stop `gen` fails `is_valid(gen)` / `run_if_valid(gen, ...)`
        EVEN AFTER a paired user explicitly calls `resume()` for new operations.
      - `relay_lock` serializes concurrent desktop GUI relays so shared clipboard/foreground state
        cannot interleave.
    """

    def __init__(self, killswitch: KillSwitch | None = None) -> None:
        self.killswitch = killswitch or KillSwitch()
        self._lock = self.killswitch._lock
        self.relay_lock = threading.Lock()

    @property
    def is_stopped(self) -> bool:
        return self.killswitch.stopped

    @property
    def generation(self) -> int:
        return self.killswitch.generation

    def snapshot(self) -> int:
        """Capture current generation or raise ControlLockedError if Emergency Stop is active."""
        gen = self.killswitch.snapshot()
        if gen is None:
            raise ControlLockedError("当前处于急停锁定状态，请先在手机点击「恢复控制」")
        return gen

    def trip(self) -> int:
        """Immediately block all in-flight and future local actions and advance generation."""
        return self.killswitch.trip()

    def resume(self) -> int:
        """Explicitly unlock control for NEW operations while keeping all pre-stop generations invalid."""
        return self.killswitch.reset()

    def is_valid(self, gen: int) -> bool:
        return self.killswitch.is_valid(gen)

    def run_if_valid(self, gen: int, fn: Callable[..., T], *args: Any, **kwargs: Any) -> tuple[bool, T | None]:
        """Atomically verify generation & stop state, then commit a short local side effect."""
        return self.killswitch.run_if_valid(gen, fn, *args, **kwargs)
