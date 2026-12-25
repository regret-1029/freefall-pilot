"""Zero-dependency offline Windows Chinese TTS engine with instant barge-in cancellation.

Runs a lightweight persistent hidden PowerShell `System.Speech.Synthesis.SpeechSynthesizer`
worker (preferring installed zh-CN voices such as Microsoft Huihui Desktop) so subsequent
utterances start with <30ms latency, never spawn visible console windows, never upload text
to the cloud, and cancel instantaneously when the user starts speaking or trips E-Stop.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import threading
from typing import Any, Callable

logger = logging.getLogger("pilot.tts")

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+")
_MD_DECOR_RE = re.compile(r"[#*_~>|]+")
_WS_RE = re.compile(r"\s+")

_PS_TTS_WORKER = r'''
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$synth.SetOutputToDefaultAudioDevice()
$synth.Rate = 1
$synth.Volume = 100
$selected = ""
foreach ($v in $synth.GetInstalledVoices()) {
    if ($v.Enabled -and $v.VoiceInfo.Culture.Name -like "zh*") {
        $synth.SelectVoice($v.VoiceInfo.Name)
        $selected = $v.VoiceInfo.Name
        break
    }
}
if (-not $selected) {
    $selected = $synth.Voice.Name
}
$syncObj = [System.Object]::new()
$null = Register-ObjectEvent -InputObject $synth -EventName SpeakCompleted -Action {
    [Console]::Out.WriteLine('{"event":"done"}')
    [Console]::Out.Flush()
}
$readyJson = @{ event = "ready"; voice = $selected } | ConvertTo-Json -Compress
[Console]::Out.WriteLine($readyJson)
[Console]::Out.Flush()

while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    try {
        $msg = $line | ConvertFrom-Json
        if ($msg.cmd -eq "stop") {
            $synth.SpeakAsyncCancelAll()
            [Console]::Out.WriteLine('{"event":"stopped"}')
            [Console]::Out.Flush()
        } elseif ($msg.cmd -eq "speak" -and $msg.text) {
            $synth.SpeakAsyncCancelAll()
            [Console]::Out.WriteLine('{"event":"started"}')
            [Console]::Out.Flush()
            $null = $synth.SpeakAsync([string]$msg.text)
        } elseif ($msg.cmd -eq "quit") {
            $synth.SpeakAsyncCancelAll()
            break
        }
    } catch {
        [Console]::Out.WriteLine('{"event":"error"}')
        [Console]::Out.Flush()
    }
}
$synth.Dispose()
'''


def clean_text_for_tts(raw: str, *, max_chars: int = 180) -> str:
    """Turn an AI Markdown/code response into a crisp, pleasant spoken Chinese summary."""
    text = str(raw or "").strip()
    if not text:
        return ""
    had_code = bool(_CODE_FENCE_RE.search(text))
    text = _CODE_FENCE_RE.sub("。", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _URL_RE.sub("", text)
    text = _MD_DECOR_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip(" ，,;；:：。.!！?？")
    if not text and had_code:
        return "代码已经生成好了，请查看电脑屏幕。"
    if len(text) > max_chars:
        cut = text[:max_chars]
        # Prefer ending cleanly on a natural Chinese/ASCII sentence boundary
        for sep in ("。", "！", "？", "；", ".", "!", "?"):
            pos = cut.rfind(sep)
            if pos >= int(max_chars * 0.45):
                cut = cut[: pos + 1]
                break
        else:
            cut = cut.rstrip(" ，,、") + "，完整内容请看屏幕。"
        text = cut
    elif had_code and len(text) < max_chars - 12:
        text = text.rstrip("。") + "，代码细节请看屏幕。"
    return text


class LocalTtsEngine:
    """Thread-safe persistent offline Windows SAPI synthesizer with instant interruption."""

    def __init__(self, *, on_speaking_change: Callable[[bool], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._ready_evt = threading.Event()
        self._speaking = False
        self._voice_name = ""
        self._closed = False
        self._on_speaking_change = on_speaking_change

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._speaking

    @property
    def voice_name(self) -> str:
        with self._lock:
            return self._voice_name

    def available(self) -> bool:
        return sys.platform == "win32"

    def _set_speaking(self, val: bool) -> None:
        changed = False
        with self._lock:
            if self._speaking != val:
                self._speaking = val
                changed = True
        if changed and callable(self._on_speaking_change):
            try:
                self._on_speaking_change(val)
            except Exception:
                pass

    def _ensure_started(self) -> subprocess.Popen[str] | None:
        if sys.platform != "win32" or self._closed:
            return None
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            self._ready_evt.clear()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_TTS_WORKER],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=flags,
                )
            except Exception as exc:
                logger.warning("Failed to spawn offline TTS worker: %s", exc)
                return None
            self._proc = proc

        def _read_loop() -> None:
            try:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    kind = ev.get("event")
                    if kind == "ready":
                        with self._lock:
                            self._voice_name = str(ev.get("voice") or "")
                        self._ready_evt.set()
                    elif kind == "started":
                        self._set_speaking(True)
                    elif kind in ("done", "stopped", "error"):
                        self._set_speaking(False)
            except Exception:
                pass
            finally:
                self._set_speaking(False)
                self._ready_evt.set()

        t = threading.Thread(target=_read_loop, name="pilot-tts-reader", daemon=True)
        self._reader = t
        t.start()
        self._ready_evt.wait(timeout=6.0)
        return proc if proc.poll() is None else None

    def prewarm(self) -> None:
        """Optionally warm up the PowerShell SAPI synthesizer in a background thread."""
        if not self.available() or self._closed:
            return
        threading.Thread(target=self._ensure_started, name="pilot-tts-prewarm", daemon=True).start()

    def speak(self, text: str, *, clean: bool = True, max_chars: int = 180) -> bool:
        spoken = clean_text_for_tts(text, max_chars=max_chars) if clean else str(text or "").strip()
        if not spoken or not self.available() or self._closed:
            return False
        proc = self._ensure_started()
        if proc is None or proc.stdin is None:
            return False
        try:
            payload = json.dumps({"cmd": "speak", "text": spoken}, ensure_ascii=False)
            with self._lock:
                proc.stdin.write(payload + "\n")
                proc.stdin.flush()
            self._set_speaking(True)
            return True
        except Exception as exc:
            logger.debug("TTS speak failed: %s", exc)
            self._set_speaking(False)
            return False

    def stop(self) -> None:
        """Immediately cancel any ongoing speech (barge-in / E-Stop)."""
        self._set_speaking(False)
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return
            try:
                proc.stdin.write('{"cmd":"stop"}\n')
                proc.stdin.flush()
            except Exception:
                pass

    def close(self) -> None:
        self._closed = True
        self._set_speaking(False)
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.write('{"cmd":"quit"}\n')
                    proc.stdin.flush()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
