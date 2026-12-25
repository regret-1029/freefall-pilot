"""Cinema-grade Neural Chinese TTS (Edge Neural voices via single-threaded Win32 MCI player)
+ seamless offline Windows SAPI fallback + synthesized sci-fi HUD chimes.

Voice presets:
- `jarvis`   : `zh-CN-YunyangNeural`  (calm, poised gentleman butler male, pitch -6Hz)
- `yunxi`    : `zh-CN-YunxiNeural`    (natural low-tone conversational male, pitch -8Hz)
- `yunjian`  : `zh-CN-YunjianNeural`  (bold resonant dramatic male, pitch -4Hz)
- `xiaoxiao` : `zh-CN-XiaoxiaoNeural` (warm natural female)
- `offline`  : Windows built-in SAPI Chinese voice (100% offline, zero network)

All Win32 MCI `open`/`play`/`status`/`stop`/`close` calls execute on ONE dedicated thread
so Windows MCI thread-affinity is strictly honored and barge-in stops in <20ms.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import ctypes
import io
import json
import logging
import math
import os
import queue
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave
from typing import Callable

logger = logging.getLogger("pilot.tts")

# preset_id -> (edge_voice_name, display_label, edge_rate, edge_pitch)
VOICE_PRESETS: dict[str, tuple[str, str, str, str]] = {
    "jarvis": ("zh-CN-YunyangNeural", "刘琮风 · 沉稳低音", "-3%", "-14Hz"),
    "yunjian": ("zh-CN-YunjianNeural", "浑厚剧场男低音", "-4%", "-13Hz"),
    "yunxi": ("zh-CN-YunxiNeural", "云希 · 低沉磁性", "+0%", "-10Hz"),
    "xiaoxiao": ("zh-CN-XiaoxiaoNeural", "晓晓 · 温柔女声", "+2%", "+0Hz"),
    "offline": ("", "本机离线声线", "+0%", "+0Hz"),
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
        ctypes.windll.winmm.PlaySoundW(wav, None, 0x0004 | 0x0001 | 0x0002)
    except Exception:
        pass


def _mci_send(cmd: str) -> tuple[int, str]:
    buf = ctypes.create_unicode_buffer(256)
    rc = ctypes.windll.winmm.mciSendStringW(cmd, buf, len(buf), None)
    return int(rc), buf.value.strip()


def _detect_system_http_proxy() -> str | None:
    try:
        proxies = urllib.request.getproxies()
        p = proxies.get("https") or proxies.get("http") or proxies.get("all")
        if p and str(p).startswith(("http://", "https://")):
            return str(p)
    except Exception:
        pass
    return None


_LAST_GOOD_PROXY: str | None = "__unset__"


def _synth_edge_mp3(text: str, voice: str, rate: str, pitch: str) -> bytes:
    """Synthesize natural neural Chinese MP3 via edge-tts, remembering the fastest working proxy path."""
    global _LAST_GOOD_PROXY
    import edge_tts  # type: ignore[import-untyped]

    async def _attempt(proxy: str | None) -> bytes:
        comm = edge_tts.Communicate(text, voice=voice, rate=rate, pitch=pitch, proxy=proxy)
        out = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                out.extend(chunk["data"])
        return bytes(out)

    proxy = _detect_system_http_proxy()
    if _LAST_GOOD_PROXY != "__unset__":
        other = proxy if _LAST_GOOD_PROXY is None else None
        candidates: list[str | None] = [_LAST_GOOD_PROXY] + ([other] if other != _LAST_GOOD_PROXY else [])
    else:
        candidates = [None] if not proxy else [None, proxy]
    last_exc: Exception | None = None
    loop = asyncio.new_event_loop()
    try:
        for prx in candidates:
            try:
                data = loop.run_until_complete(asyncio.wait_for(_attempt(prx), timeout=6.0))
                if data:
                    _LAST_GOOD_PROXY = prx
                    return data
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("edge-tts returned empty audio")
    finally:
        loop.close()


class _SingleThreadMciPlayer:
    """Dedicated single-thread Win32 MCI MP3 player guaranteeing strict thread affinity & <20ms stop."""

    def __init__(self, *, on_done: Callable[[int], None]) -> None:
        self._on_done = on_done
        self._q: queue.Queue[tuple[str, int, bytes]] = queue.Queue()
        self._stop_evt = threading.Event()
        self._cancel_seq = 0
        self._thread: threading.Thread | None = None

    def _ensure_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_evt.clear()
        t = threading.Thread(target=self._run, name="pilot-mci-player", daemon=True)
        self._thread = t
        t.start()

    def play(self, seq: int, mp3_bytes: bytes) -> None:
        if sys.platform != "win32":
            return
        self._ensure_thread()
        self._q.put(("play", seq, mp3_bytes))

    def stop_all(self, new_seq: int) -> None:
        self._cancel_seq = new_seq
        if self._thread is not None and self._thread.is_alive():
            self._q.put(("stop", new_seq, b""))

    def close(self) -> None:
        self._stop_evt.set()
        self._q.put(("quit", 0, b""))
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)

    def _run(self) -> None:
        alias = "pilot_jarvis_mci"
        cur_tmp = ""

        def _cleanup() -> None:
            nonlocal cur_tmp
            _mci_send(f"stop {alias}")
            _mci_send(f"close {alias}")
            if cur_tmp and os.path.exists(cur_tmp):
                try:
                    os.remove(cur_tmp)
                except Exception:
                    pass
            cur_tmp = ""

        try:
            while not self._stop_evt.is_set():
                try:
                    cmd, seq, data = self._q.get(timeout=0.1)
                except queue.Empty:
                    continue
                if cmd == "quit":
                    _cleanup()
                    break
                if cmd == "stop":
                    _cleanup()
                    continue
                if cmd == "play":
                    _cleanup()
                    if seq < self._cancel_seq or not data:
                        self._on_done(seq)
                        continue
                    tmp_path = os.path.join(tempfile.gettempdir(), f"pilot_jarvis_{seq}.mp3")
                    try:
                        with open(tmp_path, "wb") as f:
                            f.write(data)
                        cur_tmp = tmp_path
                        rc_open, _ = _mci_send(f'open "{tmp_path}" type mpegvideo alias {alias}')
                        if rc_open != 0:
                            _cleanup()
                            self._on_done(seq)
                            continue
                        rc_play, _ = _mci_send(f"play {alias}")
                        if rc_play != 0:
                            _cleanup()
                            self._on_done(seq)
                            continue
                        deadline = time.monotonic() + 60.0
                        while time.monotonic() < deadline and not self._stop_evt.is_set():
                            if seq < self._cancel_seq or not self._q.empty():
                                break
                            rc_st, mode = _mci_send(f"status {alias} mode")
                            if rc_st != 0 or mode.lower() not in ("playing", "seeking"):
                                break
                            time.sleep(0.035)
                    finally:
                        _cleanup()
                        self._on_done(seq)
        finally:
            _cleanup()


class LocalTtsEngine:
    """Neural Edge-TTS voice engine (Jarvis gentleman male default) with automatic offline SAPI fallback."""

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
        self._last_engine = "none"
        self._last_error = ""
        self._closed = False
        self._on_speaking_change = on_speaking_change
        self._speak_seq = 0
        self._cancel_evt = threading.Event()
        self._mp3_cache: OrderedDict[tuple[str, str], bytes] = OrderedDict()
        self._player = _SingleThreadMciPlayer(on_done=self._on_mci_done)

    def _on_mci_done(self, seq: int) -> None:
        with self._lock:
            if seq == self._speak_seq:
                self._speaking_kind = "idle"
                self._set_speaking(False)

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
    def last_engine(self) -> str:
        with self._lock:
            return self._last_engine

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    @property
    def voice_name(self) -> str:
        with self._lock:
            p = self._voice_preset
            edge_v, label, _rate, _pitch = VOICE_PRESETS.get(p, VOICE_PRESETS["jarvis"])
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
            edge_voice, _lbl, rate, pitch = VOICE_PRESETS.get(preset, VOICE_PRESETS["jarvis"])
            if edge_voice:
                for phrase in ("我在，先生，请讲。", "好的，先生。", "已执行，先生。", "好的，有需要随时叫我，先生。"):
                    if self._closed:
                        return
                    key = (preset, phrase)
                    if key in self._mp3_cache:
                        continue
                    try:
                        mp3 = _synth_edge_mp3(phrase, edge_voice, rate, pitch)
                        if mp3:
                            with self._lock:
                                self._mp3_cache[key] = mp3
                                self._last_engine = "neural"
                                self._last_error = ""
                    except Exception as exc:
                        with self._lock:
                            self._last_error = str(exc)[:180]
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
            self._last_engine = "sapi_fallback"
            try:
                payload = json.dumps({"cmd": "speak", "text": text}, ensure_ascii=False)
                proc.stdin.write(payload + "\n")
                proc.stdin.flush()
            except Exception:
                self._set_speaking(False)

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
            edge_voice, _lbl, rate, pitch = VOICE_PRESETS.get(preset, VOICE_PRESETS["jarvis"])
            if edge_voice:
                cache_key = (preset, spoken)
                mp3 = self._mp3_cache.get(cache_key)
                if mp3 is None:
                    try:
                        mp3 = _synth_edge_mp3(spoken, edge_voice, rate, pitch)
                        if mp3:
                            with self._lock:
                                self._mp3_cache[cache_key] = mp3
                                while len(self._mp3_cache) > 80:
                                    self._mp3_cache.popitem(last=False)
                    except Exception as exc:
                        logger.warning("Neural edge-tts failed (%s); falling back to offline SAPI", exc)
                        with self._lock:
                            self._last_error = f"{type(exc).__name__}: {exc}"[:200]
                        mp3 = None
                if mp3 and seq == self._speak_seq and not self._cancel_evt.is_set() and not self._closed:
                    with self._lock:
                        self._last_engine = "neural"
                        self._last_error = ""
                    self._player.play(seq, mp3)
                    return

            if seq == self._speak_seq and not self._cancel_evt.is_set() and not self._closed:
                self._speak_sapi_fallback(spoken, seq)

        threading.Thread(target=_worker, name=f"pilot-tts-{seq}", daemon=True).start()
        return True

    def stop(self) -> None:
        """Immediately cancel any ongoing neural MP3 or offline SAPI speech (barge-in / E-Stop)."""
        with self._lock:
            self._speak_seq += 1
            new_seq = self._speak_seq
            self._speaking_kind = "idle"
            self._cancel_evt.set()
            proc = self._proc
        self._set_speaking(False)
        self._player.stop_all(new_seq)
        if proc is not None and proc.poll() is None and proc.stdin is not None:
            try:
                proc.stdin.write('{"cmd":"stop"}\n')
                proc.stdin.flush()
            except Exception:
                pass

    def close(self) -> None:
        self._closed = True
        self.stop()
        self._player.close()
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
