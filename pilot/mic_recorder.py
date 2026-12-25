"""Zero-dependency native Win32 (winmm.dll) local microphone recorder for desktop workbench voice chat.

Captures 16 kHz / 16-bit / mono PCM directly into in-memory RIFF WAV bytes so
`OfflineSenseVoiceWorker` can transcribe with zero resampling, zero external pip
dependencies, and zero WebView2 permission dialogs.

Privacy invariant: ONLY invoked from loopback-only desktop workbench routes after
explicit user click/press on the PC — never reachable from remote mobile devices.
"""

from __future__ import annotations

import array
import ctypes
from ctypes import wintypes
import io
import logging
import math
import sys
import threading
import time
import wave
from typing import Any

logger = logging.getLogger("pilot.mic")

SAMPLE_RATE = 16000
CHANNELS = 1
BITS_PER_SAMPLE = 16
BLOCK_ALIGN = CHANNELS * (BITS_PER_SAMPLE // 8)
BYTES_PER_SEC = SAMPLE_RATE * BLOCK_ALIGN

_WAVE_MAPPER = 0xFFFFFFFF
_WAVE_FORMAT_PCM = 1
_CALLBACK_EVENT = 0x00050000
_WHDR_DONE = 0x00000001
_WAIT_OBJECT_0 = 0x00000000

_CHUNK_MS = 50
_CHUNK_BYTES = int(SAMPLE_RATE * (_CHUNK_MS / 1000.0)) * BLOCK_ALIGN  # 1600 bytes = 50ms
_NUM_BUFFERS = 6


class _WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WAVEHDR(ctypes.Structure):
    # Natural C alignment required on x64 Windows (48 bytes).
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


def mic_device_count() -> int:
    """Return number of Windows audio input (microphone) devices detected by winmm."""
    if sys.platform != "win32":
        return 0
    try:
        return int(ctypes.windll.winmm.waveInGetNumDevs())
    except Exception:
        return 0


def mic_available() -> bool:
    return mic_device_count() > 0


def pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS) -> bytes:
    """Wrap raw little-endian 16-bit PCM frames in a standard RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def compute_pcm16_level(pcm_bytes: bytes) -> float:
    """Compute a responsive normalized RMS audio meter level in [0.0, 1.0]."""
    if len(pcm_bytes) < 2:
        return 0.0
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if not samples:
        return 0.0
    sq_sum = 0.0
    for s in samples:
        sq_sum += s * s
    rms = math.sqrt(sq_sum / len(samples)) / 32768.0
    # Boost conversational speech range (0.01..0.22 RMS) into a lively 0..1 meter.
    return max(0.0, min(1.0, (rms / 0.16) ** 0.72))


class LocalMicRecorder:
    """Thread-safe native Windows microphone recorder with live RMS level telemetry."""

    def __init__(self, *, max_seconds: float = 60.0) -> None:
        self.max_seconds = float(max(5.0, max_seconds))
        self._lock = threading.Lock()
        self._recording = False
        self._started_at = 0.0
        self._level = 0.0
        self._last_error = ""
        self._stop_evt = threading.Event()
        self._done_evt = threading.Event()
        self._done_evt.set()
        self._thread: threading.Thread | None = None
        self._pcm_chunks: list[bytes] = []
        self._hwi: int = 0
        self._win_event: int = 0

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    def status(self) -> dict[str, Any]:
        with self._lock:
            rec = self._recording
            elapsed = round(max(0.0, time.monotonic() - self._started_at), 2) if rec else 0.0
            level = round(self._level, 3) if rec else 0.0
            err = self._last_error
        count = mic_device_count()
        return {
            "recording": rec,
            "elapsed_s": elapsed,
            "level": level,
            "mic_available": count > 0,
            "mic_count": count,
            "last_error": err,
        }

    def start(
        self,
        *,
        auto_stop_silence_s: float = 0.0,
        no_speech_timeout_s: float = 9.0,
        on_auto_stop: Any = None,
    ) -> dict[str, Any]:
        if sys.platform != "win32":
            raise RuntimeError("本机麦克风直录仅支持 Windows 桌面端")
        if not mic_available():
            raise RuntimeError("未检测到可用麦克风设备，请检查电脑录音输入设置")

        with self._lock:
            if self._recording:
                return self.status()
            self._pcm_chunks = []
            self._level = 0.0
            self._last_error = ""
            self._stop_evt.clear()
            self._done_evt.clear()

        ready_evt = threading.Event()
        open_error: list[str] = []

        def _capture_loop() -> None:
            winmm = ctypes.windll.winmm
            kernel32 = ctypes.windll.kernel32
            kernel32.CreateEventW.restype = wintypes.HANDLE
            kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            winmm.waveInOpen.argtypes = [
                ctypes.POINTER(ctypes.c_void_p),
                wintypes.UINT,
                ctypes.POINTER(_WAVEFORMATEX),
                ctypes.c_size_t,
                ctypes.c_size_t,
                wintypes.DWORD,
            ]
            winmm.waveInOpen.restype = wintypes.UINT
            winmm.waveInPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
            winmm.waveInPrepareHeader.restype = wintypes.UINT
            winmm.waveInAddBuffer.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
            winmm.waveInAddBuffer.restype = wintypes.UINT
            winmm.waveInStart.argtypes = [ctypes.c_void_p]
            winmm.waveInStart.restype = wintypes.UINT
            winmm.waveInReset.argtypes = [ctypes.c_void_p]
            winmm.waveInReset.restype = wintypes.UINT
            winmm.waveInUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wintypes.UINT]
            winmm.waveInUnprepareHeader.restype = wintypes.UINT
            winmm.waveInClose.argtypes = [ctypes.c_void_p]
            winmm.waveInClose.restype = wintypes.UINT

            h_event = kernel32.CreateEventW(None, False, False, None)
            if not h_event:
                open_error.append("无法创建 Windows 音频同步事件")
                ready_evt.set()
                self._done_evt.set()
                return

            wfx = _WAVEFORMATEX(
                wFormatTag=_WAVE_FORMAT_PCM,
                nChannels=CHANNELS,
                nSamplesPerSec=SAMPLE_RATE,
                nAvgBytesPerSec=BYTES_PER_SEC,
                nBlockAlign=BLOCK_ALIGN,
                wBitsPerSample=BITS_PER_SAMPLE,
                cbSize=0,
            )
            hwi = ctypes.c_void_p(0)
            mmr = winmm.waveInOpen(
                ctypes.byref(hwi),
                _WAVE_MAPPER,
                ctypes.byref(wfx),
                int(h_event),
                0,
                _CALLBACK_EVENT,
            )
            if mmr != 0 or not hwi.value:
                kernel32.CloseHandle(h_event)
                open_error.append(f"无法打开电脑麦克风（winmm 错误码 {mmr}），请确认麦克风未被占用或静音")
                ready_evt.set()
                self._done_evt.set()
                return

            hdr_size = ctypes.sizeof(_WAVEHDR)
            raw_bufs = [ctypes.create_string_buffer(_CHUNK_BYTES) for _ in range(_NUM_BUFFERS)]
            hdrs: list[_WAVEHDR] = []
            prepared_count = 0
            try:
                for idx, raw_b in enumerate(raw_bufs):
                    hdr = _WAVEHDR()
                    hdr.lpData = ctypes.addressof(raw_b)
                    hdr.dwBufferLength = _CHUNK_BYTES
                    hdr.dwUser = idx
                    rc_p = winmm.waveInPrepareHeader(hwi, ctypes.byref(hdr), hdr_size)
                    if rc_p != 0:
                        raise RuntimeError(f"waveInPrepareHeader failed ({rc_p})")
                    hdrs.append(hdr)
                    prepared_count += 1
                    rc_a = winmm.waveInAddBuffer(hwi, ctypes.byref(hdr), hdr_size)
                    if rc_a != 0:
                        raise RuntimeError(f"waveInAddBuffer failed ({rc_a})")

                rc_s = winmm.waveInStart(hwi)
                if rc_s != 0:
                    raise RuntimeError(f"waveInStart failed ({rc_s})")

                with self._lock:
                    self._recording = True
                    self._started_at = time.monotonic()
                    self._hwi = int(hwi.value)
                    self._win_event = int(h_event)
                ready_evt.set()

                deadline = time.monotonic() + self.max_seconds
                noise_floor = 0.04
                hot_frames = 0
                silent_frames = 0
                heard_speech = False
                auto_silence_frames = max(6, int(round(auto_stop_silence_s / (_CHUNK_MS / 1000.0)))) if auto_stop_silence_s > 0 else 0
                auto_triggered = False

                while not self._stop_evt.is_set() and time.monotonic() < deadline:
                    kernel32.WaitForSingleObject(h_event, 80)
                    for idx, hdr in enumerate(hdrs):
                        if hdr.dwFlags & _WHDR_DONE:
                            n = int(hdr.dwBytesRecorded)
                            if n > 0:
                                chunk = raw_bufs[idx].raw[:n]
                                lvl = compute_pcm16_level(chunk)
                                with self._lock:
                                    self._pcm_chunks.append(chunk)
                                    self._level = lvl
                                if auto_silence_frames > 0:
                                    thresh = max(0.11, min(0.40, noise_floor * 2.4 + 0.055))
                                    if not heard_speech:
                                        if lvl > thresh:
                                            hot_frames += 1
                                            if hot_frames >= 2:
                                                heard_speech = True
                                                silent_frames = 0
                                        else:
                                            hot_frames = 0
                                            noise_floor = noise_floor * 0.93 + lvl * 0.07
                                            if (time.monotonic() - self._started_at) >= max(3.0, no_speech_timeout_s):
                                                auto_triggered = True
                                                self._stop_evt.set()
                                    else:
                                        if lvl > thresh * 0.72:
                                            silent_frames = 0
                                        else:
                                            silent_frames += 1
                                            if silent_frames >= auto_silence_frames:
                                                auto_triggered = True
                                                self._stop_evt.set()
                            if not self._stop_evt.is_set():
                                hdr.dwBytesRecorded = 0
                                hdr.dwFlags &= ~_WHDR_DONE
                                winmm.waveInAddBuffer(hwi, ctypes.byref(hdr), hdr_size)

                # Stop and flush any partially-filled buffers cleanly
                winmm.waveInReset(hwi)
                time.sleep(0.03)
                for idx, hdr in enumerate(hdrs):
                    if (hdr.dwFlags & _WHDR_DONE) and int(hdr.dwBytesRecorded) > 0:
                        chunk = raw_bufs[idx].raw[: int(hdr.dwBytesRecorded)]
                        with self._lock:
                            self._pcm_chunks.append(chunk)
                if auto_triggered and callable(on_auto_stop):
                    threading.Thread(target=on_auto_stop, name="pilot-mic-autostop", daemon=True).start()
            except Exception as exc:
                logger.warning("LocalMicRecorder capture error: %s", exc)
                if not ready_evt.is_set():
                    open_error.append(str(exc))
                    ready_evt.set()
                with self._lock:
                    self._last_error = str(exc)
            finally:
                try:
                    winmm.waveInReset(hwi)
                except Exception:
                    pass
                for i in range(prepared_count):
                    try:
                        winmm.waveInUnprepareHeader(hwi, ctypes.byref(hdrs[i]), hdr_size)
                    except Exception:
                        pass
                try:
                    winmm.waveInClose(hwi)
                except Exception:
                    pass
                try:
                    kernel32.CloseHandle(h_event)
                except Exception:
                    pass
                with self._lock:
                    self._recording = False
                    self._level = 0.0
                    self._hwi = 0
                    self._win_event = 0
                self._done_evt.set()

        t = threading.Thread(target=_capture_loop, name="pilot-local-mic", daemon=True)
        self._thread = t
        t.start()
        ready_evt.wait(timeout=3.0)
        if open_error:
            self._done_evt.wait(timeout=2.0)
            raise RuntimeError(open_error[0])
        if not self.is_recording:
            raise RuntimeError("麦克风启动超时，请重试")
        return self.status()

    def stop(self) -> tuple[bytes, float]:
        """Stop recording and return `(wav_bytes, duration_s)`."""
        with self._lock:
            was_rec = self._recording or not self._done_evt.is_set()
        if not was_rec:
            return b"", 0.0
        self._stop_evt.set()
        self._done_evt.wait(timeout=3.0)
        with self._lock:
            pcm = b"".join(self._pcm_chunks)
            self._pcm_chunks = []
        if not pcm:
            return b"", 0.0
        duration_s = round(len(pcm) / float(BYTES_PER_SEC), 2)
        return pcm16_to_wav(pcm), duration_s

    def cancel(self) -> None:
        """Stop recording immediately and discard captured audio."""
        self._stop_evt.set()
        self._done_evt.wait(timeout=2.0)
        with self._lock:
            self._pcm_chunks = []
            self._recording = False
            self._level = 0.0
