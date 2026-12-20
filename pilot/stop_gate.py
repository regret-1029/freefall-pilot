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
        self._lock = threading.RLock()
        self.relay_lock = threading.Lock()
        self._generation: int = 1
        self._stopped: bool = False

    @property
    def is_stopped(self) -> bool:
        with self._lock:
            return self._stopped

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def snapshot(self) -> int:
        """Capture current generation or raise ControlLockedError if Emergency Stop is active."""
        with self._lock:
            if self._stopped or self.killswitch.stopped:
                raise ControlLockedError("当前处于急停锁定状态，请先在手机点击「恢复控制」")
            return self._generation

    def trip(self) -> int:
        """Immediately block all in-flight and future local actions and advance generation."""
        with self._lock:
            self._stopped = True
            self._generation += 1
            self.killswitch.trip()
            return self._generation

    def resume(self) -> int:
        """Explicitly unlock control for NEW operations while keeping all pre-stop generations invalid."""
        with self._lock:
            self._stopped = False
            self._generation += 1
            self.killswitch.reset()
            return self._generation

    def is_valid(self, gen: int) -> bool:
        with self._lock:
            return (not self._stopped) and (not self.killswitch.stopped) and self._generation == gen

    def run_if_valid(self, gen: int, fn: Callable[..., T], *args: Any, **kwargs: Any) -> tuple[bool, T | None]:
        """Atomically verify generation & stop state, then commit a short local side effect."""
        with self._lock:
            if self._stopped or self.killswitch.stopped or self._generation != gen:
                return False, None
            return True, fn(*args, **kwargs)
