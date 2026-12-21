"""Lazy persistent offline SenseVoice ASR worker reusing local sherpa-onnx installation.

Never opens the PC microphone. Spawns on first /api/v1/transcribe request when
voice-ai-launcher (8787) is not running, keeping the ONNX model warm in memory.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger("pilot.asr")

_WORKER_SCRIPT = r'''
import base64, io, json, re, sys, wave
from pathlib import Path
import numpy as np
import sherpa_onnx

models_dir = Path(sys.argv[1]) / "models" / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
model_path = models_dir / "model.int8.onnx"
if not model_path.exists():
    model_path = models_dir / "model.onnx"
tokens_path = models_dir / "tokens.txt"

rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=str(model_path),
    tokens=str(tokens_path),
    num_threads=4,
    use_itn=True,
    language="auto",
    debug=False,
)
print(json.dumps({"ready": True}), flush=True)

TARGET_SR = 16000
TAG_RE = re.compile(r"<\|[^|]+\|>")

for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
        wav_bytes = base64.b64decode(req["wav_b64"])
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if sw != 2:
            raise ValueError("Only 16-bit PCM WAV supported")
        data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            data = data.reshape(-1, ch).mean(axis=1)
        if sr != TARGET_SR and len(data) > 0:
            n_out = max(1, int(round(len(data) * TARGET_SR / sr)))
            x_old = np.linspace(0.0, 1.0, num=len(data), endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
            data = np.interp(x_new, x_old, data).astype(np.float32)
        if len(data) < int(0.15 * TARGET_SR):
            print(json.dumps({"ok": False, "text": "", "message": "说话时间太短，请按住多说一会"}, ensure_ascii=False), flush=True)
            continue
        rms = float(np.sqrt(np.mean(data * data)))
        if rms < 0.004:
            print(json.dumps({"ok": False, "text": "", "message": "未检测到人声，请靠近麦克风说话"}, ensure_ascii=False), flush=True)
            continue
        stream = rec.create_stream()
        stream.accept_waveform(TARGET_SR, data.tolist())
        rec.decode_stream(stream)
        text = TAG_RE.sub("", stream.result.text).strip()
        if not text:
            print(json.dumps({"ok": False, "text": "", "message": "没有听清，请靠近麦克风再试一次"}, ensure_ascii=False), flush=True)
        else:
            print(json.dumps({"ok": True, "text": text}, ensure_ascii=False), flush=True)
    except Exception as exc:
        print(json.dumps({"ok": False, "text": "", "message": str(exc)}, ensure_ascii=False), flush=True)
'''


class OfflineSenseVoiceWorker:
    """Manages a lazy background sherpa-onnx worker process for fast offline WAV transcription."""

    def __init__(self, launcher_dir: Path) -> None:
        self.launcher_dir = launcher_dir
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()

    def _venv_python(self) -> Path:
        return self.launcher_dir / ".venv" / "Scripts" / "python.exe"

    def available(self) -> bool:
        py = self._venv_python()
        model_dir = self.launcher_dir / "models" / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
        return py.exists() and model_dir.exists()

    async def _ensure_started(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        py = self._venv_python()
        if not py.exists():
            raise RuntimeError(f"SenseVoice venv python not found: {py}")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = await asyncio.create_subprocess_exec(
            str(py),
            "-u",
            "-c",
            _WORKER_SCRIPT,
            str(self.launcher_dir),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=creationflags,
        )
        assert proc.stdout is not None
        ready_line = await asyncio.wait_for(proc.stdout.readline(), timeout=25.0)
        if not ready_line:
            err = (await proc.stderr.read()).decode("utf-8", errors="replace") if proc.stderr else ""
            raise RuntimeError(f"SenseVoice worker exited early: {err[:300]}")
        info = json.loads(ready_line.decode("utf-8", errors="replace"))
        if not info.get("ready"):
            raise RuntimeError(f"SenseVoice worker failed init: {info}")
        self._proc = proc
        logger.info("Offline SenseVoice ASR worker started (PID=%s)", proc.pid)
        return proc

    async def prewarm(self) -> None:
        """Warm up the offline SenseVoice ONNX model in the background so first voice command has 0ms cold start."""
        if not self.available():
            return
        async with self._lock:
            try:
                await self._ensure_started()
            except Exception as exc:
                logger.debug("SenseVoice background prewarm skipped: %s", exc)

    async def transcribe_wav(self, wav_bytes: bytes) -> dict[str, Any]:
        if not self.available():
            return {"ok": False, "text": "", "message": "未找到本机 SenseVoice 离线语音模型"}
        async with self._lock:
            try:
                proc = await self._ensure_started()
                assert proc.stdin is not None and proc.stdout is not None
                req = json.dumps({"wav_b64": base64.b64encode(wav_bytes).decode("ascii")}).encode("ascii") + b"\n"
                proc.stdin.write(req)
                await proc.stdin.drain()
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=20.0)
                if not raw:
                    await self.close()
                    return {"ok": False, "text": "", "message": "语音识别进程意外退出，请重试"}
                return json.loads(raw.decode("utf-8", errors="replace"))
            except Exception as exc:
                logger.warning("Offline SenseVoice transcribe failed: %s", exc)
                await self.close()
                return {"ok": False, "text": "", "message": f"离线语音识别失败：{exc}"}

    async def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
