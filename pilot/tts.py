"""Cinema-grade Neural Chinese TTS (Edge Neural voices with instant Win32 MCI playback)
+ seamless offline Windows SAPI fallback + synthesized sci-fi HUD chimes.

Voice presets:
- `jarvis`   : `zh-CN-YunjianNeural`  (calm, resonant male J.A.R.V.I.S.-style voice)
- `yunxi`    : `zh-CN-YunxiNeural`    (warm, natural male voice)
- `xiaoxiao` : `zh-CN-XiaoxiaoNeural` (gentle, natural female voice)
- `offline`  : Windows built-in SAPI Chinese voice (100% offline, zero network)

Supports instant barge-in cancellation (<30ms) whenever the user starts speaking or trips E-Stop.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import ctypes
from ctypes import wintypes
import io
import json
import logging
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from typing import Callable

logger = logging.getLogger("pilot.tts")

VOICE_PRESETS: dict[str, tuple[str, str, str]] = {
    # preset_id -> (edge_voice_name, display_label, edge_rate)
    "jarvis": ("zh-CN-YunjianNeural", "贾维斯 · 沉稳男声", "+6%"),
    "yunxi": ("zh-CN-YunxiNeural", "云希 · 清爽男声", "+6%"),
    "xiaoxiao": ("zh-CN-XiaoxiaoNeural", "晓晓 · 温柔女声", "+4%"),
    "offline": ("", "本机离线声线", "+0%"),
}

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


def _synth_chime_wav(tones: list[tuple[float, float, float]], sample_rate: int = 24000) -> bytes:
    """Synthesize a soft, futuristic HUD harmonic chime in memory as 16-bit PCM WAV."""
    samples: list[int] = []
    for freq_hz, dur_s, amp in tones:
        n = max(1, int(sample_rate * dur_s))
        for i in range(n):
            t = i / sample_rate
            # Smooth Hann attack/release so there are zero clicks or harsh pops
            env = 0.5 * (1.0 - math.cos(2.0 * math.pi * i / max(1, n - 1)))
            val = (
                0.76 * math.sin(2.0 * math.pi * freq_hz * t)
                + 0.24 * math.sin(2.0 * math.pi * (freq_hz * 1.5) * t)
            )
            samples.append(max(-32767, min(32767, int(val * env * amp * 32767))))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


_CHIME_CACHE: dict[str, bytes] = {}


def play_hud_chime(kind: str = "listen") -> None:
    """Play a subtle non-blocking sci-fi HUD chime via Win32 PlaySoundW (in-memory WAV)."""
    if sys.platform != "win32":
        return
    try:
        wav = _CHIME_CACHE.get(kind)
        if wav is None:
            if kind == "listen":
                wav = _synth_chime_wav([(528.0, 0.055, 0.20), (792.0, 0.085, 0.22)])
            elif kind == "done":
                wav = _synth_chime_wav([(740.0, 0.050, 0.16), (988.0, 0.075, 0.18)])
            elif kind == "alert":
                wav = _synth_chime_wav([(660.0, 0.070, 0.22), (880.0, 0.070, 0.22), (1046.0, 0.10, 0.24)])
            else:
                wav = _synth_chime_wav([(587.0, 0.060, 0.16)])
            _CHIME_CACHE[kind] = wav
        SND_MEMORY = 0x0004
        SND_ASYNC = 0x0001
        SND_NODEFAULT = 0x0002
        ctypes.windll.winmm.PlaySoundW(wav, None, SND_MEMORY | SND_ASYNC | SND_NODEFAULT)
    except Exception:
        pass


def _mci_send(cmd: str) -> tuple[int, str]:
    buf = ctypes.create_unicode_buffer(256)
    rc = ctypes.windll.winmm.mciSendStringW(cmd, buf, len(buf), None)
    return int(rc), buf.value.strip()


def _synth_edge_mp3(text: str, voice: str, rate: str) -> bytes:
    """Synthesize natural neural Chinese MP3 via edge-tts inside a dedicated event loop."""
    import edge_tts  # type: ignore[import-untyped]

    async def _run() -> bytes:
        comm = edge_tts.Communicate(text, voice=voice, rate=rate)
        out = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                out.extend(chunk["data"])
        return bytes(out)

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(asyncio.wait_for(_run(), timeout=8.0))
    finally:
        loop.close()


class LocalTtsEngine:
    """Neural Edge-TTS voice engine (Jarvis male default) with automatic offline SAPI fallback."""

    def __init__(
        self,
        *,
        voice_preset: str = "jarvis",
        on_speaking_change: Callable[[bool], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._voice_preset = voice_preset if voice_preset in VOICE_PRESETS else "jarvis"
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._ready_evt = threading.Event()
        self._speaking = False
        self._speaking_kind = "idle"  # idle | progress | final
        self._last_progress_at = 0.0
        self._sapi_voice_name = ""
        self._closed = False
        self._on_speaking_change = on_speaking_change
        self._speak_seq = 0
        self._cancel_evt = threading.Event()
        self._mp3_cache: OrderedDict[tuple[str, str], bytes] = OrderedDict()

    @property
    def voice_preset(self) -> str:
        with self._lock:
            return self._voice_preset

    def set_voice_preset(self, preset: str) -> str:
        p = str(preset or "jarvis").strip().lower()
        if p not in VOICE_PRESETS:
            p = "jarvis"
        with self._lock:
            self._voice_preset = p
        return p

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._speaking

    @property
    def voice_name(self) -> str:
        with self._lock:
            p = self._voice_preset
            edge_v, label, _rate = VOICE_PRESETS.get(p, VOICE_PRESETS["jarvis"])
            if edge_v:
                return f"{label} ({edge_v})"
            return self._sapi_voice_name or "Windows Offline SAPI"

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
        """Start the persistent offline SAPI fallback worker lazily."""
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
                logger.warning("Failed to spawn offline SAPI worker: %s", exc)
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
                            self._sapi_voice_name = str(ev.get("voice") or "")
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
        """Warm up quick J.A.R.V.I.S. ack phrases in cache so wake-word replies play in <20ms."""
        if not self.available() or self._closed:
            return

        def _warm() -> None:
            preset = self.voice_preset
            edge_voice, _lbl, rate = VOICE_PRESETS.get(preset, VOICE_PRESETS["jarvis"])
            if edge_voice:
                for phrase in ("我在，先生，请讲。", "好的，先生。", "好的，有需要随时叫我，先生。"):
                    if self._closed:
                        return
                    key = (preset, phrase)
                    if key in self._mp3_cache:
                        continue
                    try:
                        mp3 = _synth_edge_mp3(phrase, edge_voice, rate)
                        if mp3:
                            with self._lock:
                                self._mp3_cache[key] = mp3
                    except Exception:
                        break
            else:
                self._ensure_started()

        threading.Thread(target=_warm, name="pilot-tts-prewarm", daemon=True).start()

    def _speak_sapi_fallback(self, text: str, seq: int) -> None:
        proc = self._ensure_started()
        if proc is None or proc.stdin is None:
            self._set_speaking(False)
            return
        with self._lock:
            if seq != self._speak_seq or self._closed:
                return
            try:
                payload = json.dumps({"cmd": "speak", "text": text}, ensure_ascii=False)
                proc.stdin.write(payload + "\n")
                proc.stdin.flush()
            except Exception:
                self._set_speaking(False)

    def _play_mp3_blocking(self, mp3_bytes: bytes, seq: int) -> bool:
        alias = f"jarvis_tts_{seq}"
        tmp_path = os.path.join(tempfile.gettempdir(), f"{alias}.mp3")
        try:
            with open(tmp_path, "wb") as f:
                f.write(mp3_bytes)
            with self._lock:
                if seq != self._speak_seq or self._closed or self._cancel_evt.is_set():
                    return False
            rc_open, _ = _mci_send(f'open "{tmp_path}" type mpegvideo alias {alias}')
            if rc_open != 0:
                return False
            try:
                rc_play, _ = _mci_send(f"play {alias}")
                if rc_play != 0:
                    return False
                deadline = time.monotonic() + 60.0
                while time.monotonic() < deadline:
                    if self._closed or self._cancel_evt.is_set() or seq != self._speak_seq:
                        _mci_send(f"stop {alias}")
                        return True
                    rc_st, mode = _mci_send(f"status {alias} mode")
                    if rc_st != 0 or mode.lower() not in ("playing", "seeking"):
                        return True
                    time.sleep(0.045)
                return True
            finally:
                _mci_send(f"close {alias}")
        except Exception as exc:
            logger.debug("MCI playback error: %s", exc)
            return False
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass

    def announce_progress(self, text: str, *, min_interval_s: float = 1.8) -> bool:
        """Speak a short real-time progress update without interrupting final answers or spamming."""
        now = time.monotonic()
        with self._lock:
            if self._speaking and self._speaking_kind == "final":
                return False
            if now - self._last_progress_at < min_interval_s:
                return False
            self._last_progress_at = now
        return self.speak(text, clean=True, max_chars=70, kind="progress")

    def speak(self, text: str, *, clean: bool = True, max_chars: int = 220, kind: str = "final") -> bool:
        spoken = clean_text_for_tts(text, max_chars=max_chars) if clean else str(text or "").strip()
        if not spoken or not self.available() or self._closed:
            return False

        self.stop()
        with self._lock:
            self._speak_seq += 1
            seq = self._speak_seq
            preset = self._voice_preset
            self._speaking_kind = kind
            self._cancel_evt.clear()

        self._set_speaking(True)

        def _worker() -> None:
            edge_voice, _lbl, rate = VOICE_PRESETS.get(preset, VOICE_PRESETS["jarvis"])
            used_neural = False
            if edge_voice:
                cache_key = (preset, spoken)
                mp3 = self._mp3_cache.get(cache_key)
                if mp3 is None:
                    try:
                        mp3 = _synth_edge_mp3(spoken, edge_voice, rate)
                        if mp3:
                            with self._lock:
                                self._mp3_cache[cache_key] = mp3
                                while len(self._mp3_cache) > 40:
                                    self._mp3_cache.popitem(last=False)
                    except Exception as exc:
                        logger.debug("Neural edge-tts unavailable, falling back to offline SAPI: %s", exc)
                        mp3 = None
                if mp3 and seq == self._speak_seq and not self._cancel_evt.is_set() and not self._closed:
                    used_neural = self._play_mp3_blocking(mp3, seq)

            if not used_neural:
                if seq == self._speak_seq and not self._cancel_evt.is_set() and not self._closed:
                    self._speak_sapi_fallback(spoken, seq)
                    return

            with self._lock:
                if seq == self._speak_seq:
                    self._set_speaking(False)

        threading.Thread(target=_worker, name=f"pilot-tts-{seq}", daemon=True).start()
        return True

    def stop(self) -> None:
        """Immediately cancel any ongoing neural MP3 or offline SAPI speech (barge-in / E-Stop)."""
        with self._lock:
            self._speak_seq += 1
            self._speaking_kind = "idle"
            self._cancel_evt.set()
            proc = self._proc
        self._set_speaking(False)
        if sys.platform == "win32":
            try:
                _mci_send("close all")
            except Exception:
                pass
        if proc is not None and proc.poll() is None and proc.stdin is not None:
            try:
                proc.stdin.write('{"cmd":"stop"}\n')
                proc.stdin.flush()
            except Exception:
                pass

    def close(self) -> None:
        self._closed = True
        self.stop()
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
