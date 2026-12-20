"""Windows power management: prevent sleep and display-off during active sessions."""

from __future__ import annotations

import ctypes
import sys
import threading
import time

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


class PowerKeepAwake:
    """Calls SetThreadExecutionState with ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED.

    Screen capture stalls when the display turns off, so ES_DISPLAY_REQUIRED is mandatory
    during active tasks or screen viewing, and released cleanly once idle past timeout.
    """

    def __init__(self, enabled: bool = True, idle_release_s: int = 600) -> None:
        self.enabled = enabled
        self.idle_release_s = max(30, int(idle_release_s))
        self._lock = threading.Lock()
        self._active = False
        self._last_activity = 0.0
        self._active_leases: set[str] = set()

    def _set_state(self, flags: int) -> bool:
        if sys.platform != "win32":
            return True
        try:
            res = ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
            return res != 0
        except Exception:
            return False

    def acquire(self, lease_id: str) -> bool:
        if not self.enabled:
            return False
        with self._lock:
            self._active_leases.add(lease_id)
            self._last_activity = time.monotonic()
            if not self._active:
                ok = self._set_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
                self._active = ok
                return ok
            return True

    def touch(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._last_activity = time.monotonic()
            if not self._active:
                self._active = self._set_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)

    def release(self, lease_id: str) -> None:
        with self._lock:
            self._active_leases.discard(lease_id)
            if not self._active_leases and self._active:
                self._set_state(ES_CONTINUOUS)
                self._active = False

    def tick_idle_check(self) -> bool:
        """Release keep-awake if no active leases and idle past timeout. Returns current active state."""
        with self._lock:
            if self._active and not self._active_leases:
                if time.monotonic() - self._last_activity >= self.idle_release_s:
                    self._set_state(ES_CONTINUOUS)
                    self._active = False
            return self._active

    def close(self) -> None:
        with self._lock:
            self._active_leases.clear()
            if self._active:
                self._set_state(ES_CONTINUOUS)
                self._active = False

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active
