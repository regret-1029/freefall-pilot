"""Binary discovery and OS process-tree termination helpers for managed agents."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

_CODEX_BIN_CACHE: tuple[bool, Path | None] = (False, None)


def discover_codex_bin(explicit: str = "") -> Path | None:
    global _CODEX_BIN_CACHE
    if explicit and Path(explicit).exists():
        return Path(explicit)
    w = shutil.which("codex")
    if w:
        return Path(w)
    if _CODEX_BIN_CACHE[0]:
        return _CODEX_BIN_CACHE[1]
    found: Path | None = None
    # Windows Store OpenAI.Codex app ships codex.exe under WindowsApps (parent dir is not listable,
    # so resolve InstallLocation via Get-AppxPackage cleanly)
    if sys.platform == "win32":
        try:
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    "(Get-AppxPackage -Name 'OpenAI.Codex' | Select-Object -First 1 -ExpandProperty InstallLocation)",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            loc = proc.stdout.strip()
            if loc:
                cand = Path(loc) / "app" / "resources" / "codex.exe"
                if cand.exists():
                    found = cand
        except Exception:
            pass
    _CODEX_BIN_CACHE = (True, found)
    return found


def discover_agy_bin(explicit: str = "") -> Path | None:
    if explicit and Path(explicit).exists():
        return Path(explicit)
    w = shutil.which("agy")
    if w:
        return Path(w)
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cand = Path(local_app) / "agy" / "bin" / "agy.exe"
        if cand.exists():
            return cand
    return None


def _kill_pid_tree(pid: int) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            os.kill(pid, 9)
    except Exception:
        pass
