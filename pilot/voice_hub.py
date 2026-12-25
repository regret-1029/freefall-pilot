"""Unified Desktop Voice Hub: Smart Demand-Level Routing, Hands-Free Wake-Word VAD,
Continuous Follow-Up Conversation, Offline TTS Reply Readback & Global Win32 Hotkey.

Design invariants:
- Strictly local PC (loopback-only controls; remote mobile devices can never open PC mic).
- Hands-free wake-word listening is OPT-IN (default OFF) and visually surfaced on both
  the Dynamic Island and desktop cockpit whenever armed; E-Stop kills mic + wake + TTS immediately.
- Zero external dependencies: pure Win32 `RegisterHotKey` + `winmm.dll` VAD + offline SenseVoice + SAPI TTS.
"""

from __future__ import annotations

import asyncio
from collections import deque
import ctypes
from ctypes import wintypes
import logging
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .desktop_actions import detect_instant_desktop_action, execute_builtin_voice_command, execute_instant_desktop_action
from .game_actions import execute_input_macro, parse_fast_reflex_action
from .jarvis import JarvisBrain
from .mic_recorder import (
    BITS_PER_SAMPLE,
    BLOCK_ALIGN,
    BYTES_PER_SEC,
    CHANNELS,
    SAMPLE_RATE,
    _CALLBACK_EVENT,
    _CHUNK_BYTES,
    _NUM_BUFFERS,
    _WAVE_FORMAT_PCM,
    _WAVE_MAPPER,
    _WHDR_DONE,
    _WAVEFORMATEX,
    _WAVEHDR,
    compute_pcm16_level,
    mic_available,
    pcm16_to_wav,
)
from .orca import resolve_voice_intent
from .security import classify_command
from .stop_gate import ControlLockedError
from .tts import VOICE_PRESETS, LocalTtsEngine, clean_text_for_tts, play_hud_chime

logger = logging.getLogger("pilot.voice_hub")

# Wake words ("贾维斯" / "Jarvis" / "掌舵" / "小舵")
_WAKE_PREFIX_RE = re.compile(
    r"^(?:嘿|嗨|喂|你好|您好|嗯|哎|小)?\s*(?:贾维斯|佳维斯|嘉维斯|jarvis|掌舵同学|掌舵助手|掌舵|小舵|舵手|长舵)[，,。！!？?:：\s]*(.*)$",
    re.IGNORECASE,
)
_END_CONV_TOKEN = r"(?:好了|行了|没事了|不用了|退下吧?|结束对话|关闭对话|拜拜|再见|谢谢你?|闭嘴|安静|停止播报|别说了)"
_END_CONV_RE = re.compile(
    rf"^{_END_CONV_TOKEN}(?:[，,、\s]+{_END_CONV_TOKEN})?[。！!？?\s]*$"
)

# Deterministic demand-level intent patterns (no LLM guessing, instant routing)
_BUILTIN_PC_CONTROL_RE = re.compile(
    r"^(?:请|帮我|给我)?(?:"
    r"调大音量|音量大一点|加大音量|调高音量|声音大一点|"
    r"调小音量|音量小一点|减小音量|调低音量|声音小一点|"
    r"静音|取消静音|播放|暂停|暂停音乐|播放音乐|下一首|切歌|上一首|"
    r"截屏|截图|截个屏|返回桌面|回到桌面|显示桌面|最小化所有窗口|"
    r"复制|粘贴|撤销|全选|保存|回车|换行|关闭当前窗口|切换窗口"
    r")[。！!？?\s]*$"
)
_CODING_INTENT_RE = re.compile(
    r"(写代码|改代码|写个脚本|写脚本|修\s*bug|查\s*bug|重构|代码审查|审查代码|看\s*diff|git|分支|worktree|pytest|单元测试|报错|堆栈|函数|接口|仓库|前端|后端|python|typescript|javascript|kotlin|java|rust|golang|sql|html|css)",
    re.IGNORECASE,
)
_WRITING_INTENT_RE = re.compile(
    r"(润色|改写|写一段|写封邮件|写邮件|汇报|文案|起标题|朋友圈|小红书|公众号|演讲稿|发言稿|周报文案|翻译成)"
)
_OFFICE_INTENT_RE = re.compile(
    r"(excel|ppt|word|表格|幻灯片|演示文稿|办公文档|整理文档|日程表)"
)
_SCREEN_GUI_INTENT_RE = re.compile(
    r"(帮我点|点击一下|点一下|屏幕上的|看下屏幕|看看屏幕|帮我操作|操作一下电脑|帮我关闭那个|把桌面上的)"
)


def strip_wake_prefix(text: str) -> tuple[bool, str]:
    """Check if utterance starts with the wake word ('掌舵' / '小舵'). Returns (matched, remainder)."""
    raw = str(text or "").strip()
    if not raw:
        return False, ""
    m = _WAKE_PREFIX_RE.match(raw)
    if not m:
        return False, raw
    return True, (m.group(1) or "").strip()


def _pick_first_avail(tools: list[dict[str, Any]], candidates: list[str]) -> dict[str, Any] | None:
    by_id = {str(t.get("id") or "").lower(): t for t in tools if t.get("id")}
    for cid in candidates:
        t = by_id.get(cid.lower())
        if t and t.get("available"):
            return t
    return None


def plan_smart_voice_route(
    text: str,
    tools: list[dict[str, Any]],
    roles: dict[str, str] | None = None,
    *,
    launcher_dir: Path | None = None,
    current_agent: str = "",
    smart_route: bool = True,
) -> dict[str, Any]:
    """Deterministically decide how a spoken PC utterance should be handled.

    Returns dict with keys:
      - `kind`: "stop_takeover" | "end_conversation" | "wake_only" | "switch_agent"
                | "instant_desktop" | "builtin_pc_cmd" | "delegate_ai" | "normal"
      - `payload`: cleaned command/prompt text
      - `target_agent`: chosen agent id (when delegating/switching)
      - `target_name`: human-friendly short name
      - `reason`: concise Chinese explanation shown on Island / UI
      - `spoken_ack`: optional short TTS confirmation
      - `desktop_plan`: action plan dict when `kind == "instant_desktop"`
      - `intent`: underlying `resolve_voice_intent` dict
    """
    raw = str(text or "").strip()
    if not raw:
        return {"kind": "empty", "payload": "", "reason": "", "spoken_ack": ""}

    woke, stripped = strip_wake_prefix(raw)
    clean = stripped if woke else raw
    if woke and not clean:
        return {
            "kind": "wake_only",
            "payload": "",
            "reason": "已唤醒掌舵，进入连续对话",
            "spoken_ack": "我在，请讲。",
        }

    if _END_CONV_RE.match(clean):
        return {
            "kind": "end_conversation",
            "payload": "",
            "reason": "结束连续语音对话",
            "spoken_ack": "好的，有需要随时叫我。",
        }

    # 1. Explicit deterministic voice commands ("急停" / "切到豆包" / "让豆包..." / "控电脑...")
    intent = resolve_voice_intent(clean, tools, roles)
    ik = str(intent.get("kind") or "normal")
    if ik == "stop_takeover":
        return {
            "kind": "stop_takeover",
            "payload": clean,
            "reason": "语音触发急停",
            "spoken_ack": "已急停。",
            "intent": intent,
        }
    if ik == "switch_agent" and intent.get("target_agent"):
        tname = str(intent.get("target_name") or intent.get("target_agent"))
        return {
            "kind": "switch_agent",
            "target_agent": str(intent["target_agent"]),
            "target_name": tname,
            "payload": "",
            "reason": f"切换到 {tname}",
            "spoken_ack": f"已切换到{tname}。",
            "intent": intent,
        }
    if ik == "oneshot_delegate" and intent.get("target_agent") and intent.get("payload"):
        tname = str(intent.get("target_name") or intent.get("target_agent"))
        return {
            "kind": "delegate_ai",
            "target_agent": str(intent["target_agent"]),
            "target_name": tname,
            "payload": str(intent["payload"]),
            "reason": f"指定派发 → {tname}",
            "spoken_ack": "",
            "explicit": True,
            "intent": intent,
        }
    if ik == "pc_command" and intent.get("payload"):
        return {
            "kind": "builtin_pc_cmd",
            "payload": str(intent["payload"]),
            "reason": "本机直控命令",
            "spoken_ack": "",
            "intent": intent,
        }

    if not smart_route:
        cur = _pick_first_avail(tools, [current_agent, "ollama", "codex", "antigravity"])
        return {
            "kind": "normal",
            "target_agent": str(cur["id"]) if cur else current_agent,
            "target_name": str(cur.get("short_name") or cur["id"]) if cur else current_agent,
            "payload": clean,
            "reason": "发送到当前助手",
            "spoken_ack": "",
            "intent": intent,
        }

    # 2. Instant real-desktop open/search/app launch ("打开网页版抖音" / "在B站搜..." / "打开计算器")
    plan = detect_instant_desktop_action(clean, launcher_dir=launcher_dir)
    if plan is not None:
        title = str(plan.get("title") or "目标页面")
        return {
            "kind": "instant_desktop",
            "payload": clean,
            "desktop_plan": plan,
            "reason": f"本机直开 → {title}",
            "spoken_ack": f"好的，已为您打开{title}。",
            "intent": intent,
        }

    # 3. Direct built-in Windows media/volume/desktop controls ("调小音量" / "截屏" / "返回桌面")
    if _BUILTIN_PC_CONTROL_RE.match(clean):
        return {
            "kind": "builtin_pc_cmd",
            "payload": clean,
            "reason": "本机快捷操控",
            "spoken_ack": "",
            "intent": intent,
        }

    # 4. Demand-level smart AI routing (no need to name an AI!)
    role_map = roles or {}
    if _CODING_INTENT_RE.search(clean):
        picked = _pick_first_avail(tools, [role_map.get("coding", ""), "codex", "antigravity", "ollama"])
        if picked:
            tname = str(picked.get("short_name") or picked["id"])
            return {
                "kind": "delegate_ai",
                "target_agent": str(picked["id"]),
                "target_name": tname,
                "payload": clean,
                "reason": f"编程需求 · 自动选 {tname}",
                "spoken_ack": "",
                "intent": intent,
            }

    if _OFFICE_INTENT_RE.search(clean):
        picked = _pick_first_avail(tools, [role_map.get("office", ""), "workbuddy", "ollama"])
        if picked:
            tname = str(picked.get("short_name") or picked["id"])
            return {
                "kind": "delegate_ai",
                "target_agent": str(picked["id"]),
                "target_name": tname,
                "payload": clean,
                "reason": f"办公需求 · 自动选 {tname}",
                "spoken_ack": "",
                "intent": intent,
            }

    if _WRITING_INTENT_RE.search(clean):
        picked = _pick_first_avail(tools, [role_map.get("writing", ""), "doubao", "ollama"])
        if picked:
            tname = str(picked.get("short_name") or picked["id"])
            return {
                "kind": "delegate_ai",
                "target_agent": str(picked["id"]),
                "target_name": tname,
                "payload": clean,
                "reason": f"文案需求 · 自动选 {tname}",
                "spoken_ack": "",
                "intent": intent,
            }

    if _SCREEN_GUI_INTENT_RE.search(clean):
        picked = _pick_first_avail(tools, [role_map.get("desktop", ""), "freefall", "antigravity"])
        if picked:
            tname = str(picked.get("short_name") or picked["id"])
            return {
                "kind": "delegate_ai",
                "target_agent": str(picked["id"]),
                "target_name": tname,
                "payload": clean,
                "reason": f"控屏需求 · 自动选 {tname}",
                "spoken_ack": "",
                "intent": intent,
            }

    # Default: Conversational Q&A -> prefer fast local Ollama (instant direct reply + TTS voice response!)
    picked = _pick_first_avail(tools, ["ollama", current_agent, "codex", "antigravity"])
    tname = str(picked.get("short_name") or picked["id"]) if picked else (current_agent or "AI")
    return {
        "kind": "delegate_ai",
        "target_agent": str(picked["id"]) if picked else current_agent,
        "target_name": tname,
        "payload": clean,
        "reason": f"语音对话 · 自动选 {tname}",
        "spoken_ack": "",
        "intent": intent,
    }


class GlobalHotkeyListener:
    """Native Windows global hotkey (`Alt+Space`, with `Ctrl+Alt+V` fallback) via `RegisterHotKey`."""

    def __init__(self, *, on_trigger: Callable[[], None]) -> None:
        self._on_trigger = on_trigger
        self._stop_evt = threading.Event()
        self._ready_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._active_label: str = ""

    @property
    def active_hotkey(self) -> str:
        return self._active_label

    def start(self) -> str:
        if sys.platform != "win32":
            return ""
        if self._thread is not None and self._thread.is_alive():
            return self._active_label
        self._stop_evt.clear()
        self._ready_evt.clear()

        def _loop() -> None:
            u32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            self._thread_id = int(k32.GetCurrentThreadId())
            MOD_ALT = 0x0001
            MOD_CONTROL = 0x0002
            MOD_SHIFT = 0x0004
            MOD_NOREPEAT = 0x4000
            WM_HOTKEY = 0x0312
            WM_QUIT = 0x0012

            candidates = [
                (101, "Alt+Space", MOD_ALT | MOD_NOREPEAT, 0x20),
                (102, "Ctrl+Alt+V", MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x56),
                (103, "Alt+Shift+V", MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, 0x56),
            ]
            registered: list[tuple[int, str]] = []
            # Try Alt+Space first; also register Ctrl+Alt+V as secondary reliable alias
            for hid, label, mods, vk in candidates:
                if u32.RegisterHotKey(None, hid, mods, vk):
                    registered.append((hid, label))
                    if len(registered) >= 2:
                        break
            self._active_label = registered[0][1] if registered else ""
            self._ready_evt.set()
            if not registered:
                logger.warning("Could not register any global voice hotkey")
                return

            msg = wintypes.MSG()
            last_fire = 0.0
            try:
                while not self._stop_evt.is_set():
                    res = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if res <= 0:
                        break
                    if msg.message == WM_HOTKEY:
                        now = time.monotonic()
                        if now - last_fire >= 0.35:
                            last_fire = now
                            try:
                                self._on_trigger()
                            except Exception as exc:
                                logger.debug("Global hotkey callback error: %s", exc)
                    elif msg.message == WM_QUIT:
                        break
            finally:
                for hid, _lbl in registered:
                    try:
                        u32.UnregisterHotKey(None, hid)
                    except Exception:
                        pass
                self._active_label = ""

        t = threading.Thread(target=_loop, name="pilot-global-hotkey", daemon=True)
        self._thread = t
        t.start()
        self._ready_evt.wait(timeout=2.0)
        return self._active_label

    def stop(self) -> None:
        self._stop_evt.set()
        if sys.platform == "win32" and self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)
            except Exception:
                pass
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self._thread = None
        self._active_label = ""


class WakeWordVadListener:
    """Zero-dependency Win32 `winmm` adaptive-VAD segment capture for hands-free wake & continuous chat.

    Automatically releases the audio device whenever `should_pause()` is True (e.g., during
    TTS playback or manual push-to-talk), preventing acoustic echo and device contention.
    """

    def __init__(
        self,
        *,
        on_segment: Callable[[bytes, float], None],
        should_pause: Callable[[], bool],
        on_speech_state: Callable[[bool, float], None] | None = None,
    ) -> None:
        self._on_segment = on_segment
        self._should_pause = should_pause
        self._on_speech_state = on_speech_state
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._in_speech = False
        self._level = 0.0

    @property
    def is_running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    @property
    def level(self) -> float:
        return self._level

    def start(self) -> bool:
        if sys.platform != "win32" or not mic_available():
            return False
        if self.is_running:
            return True
        self._stop_evt.clear()
        self._running = True
        t = threading.Thread(target=self._run, name="pilot-wake-vad", daemon=True)
        self._thread = t
        t.start()
        return True

    def stop(self) -> None:
        self._stop_evt.set()
        self._running = False
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.5)
        self._thread = None
        self._in_speech = False
        self._level = 0.0

    def _run(self) -> None:
        try:
            while not self._stop_evt.is_set():
                if self._should_pause():
                    self._level = 0.0
                    self._stop_evt.wait(0.14)
                    continue
                self._capture_until_paused()
        finally:
            self._running = False
            self._level = 0.0
            self._in_speech = False

    def _capture_until_paused(self) -> None:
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
            self._stop_evt.wait(0.5)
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
        if winmm.waveInOpen(ctypes.byref(hwi), _WAVE_MAPPER, ctypes.byref(wfx), int(h_event), 0, _CALLBACK_EVENT) != 0 or not hwi.value:
            kernel32.CloseHandle(h_event)
            self._stop_evt.wait(0.5)
            return

        hdr_size = ctypes.sizeof(_WAVEHDR)
        raw_bufs = [ctypes.create_string_buffer(_CHUNK_BYTES) for _ in range(_NUM_BUFFERS)]
        hdrs: list[_WAVEHDR] = []
        prepared = 0
        pre_roll: deque[bytes] = deque(maxlen=6)  # 300ms pre-roll so "掌" is never clipped
        seg_chunks: list[bytes] = []
        noise_floor = 0.04
        hot_frames = 0
        silent_frames = 0
        in_speech = False

        try:
            for idx, raw_b in enumerate(raw_bufs):
                hdr = _WAVEHDR()
                hdr.lpData = ctypes.addressof(raw_b)
                hdr.dwBufferLength = _CHUNK_BYTES
                hdr.dwUser = idx
                if winmm.waveInPrepareHeader(hwi, ctypes.byref(hdr), hdr_size) != 0:
                    return
                hdrs.append(hdr)
                prepared += 1
                if winmm.waveInAddBuffer(hwi, ctypes.byref(hdr), hdr_size) != 0:
                    return
            if winmm.waveInStart(hwi) != 0:
                return

            while not self._stop_evt.is_set() and not self._should_pause():
                kernel32.WaitForSingleObject(h_event, 80)
                for idx, hdr in enumerate(hdrs):
                    if not (hdr.dwFlags & _WHDR_DONE):
                        continue
                    n = int(hdr.dwBytesRecorded)
                    if n > 0:
                        chunk = raw_bufs[idx].raw[:n]
                        lvl = compute_pcm16_level(chunk)
                        self._level = lvl
                        thresh = max(0.16, min(0.45, noise_floor * 3.0 + 0.08))
                        if not in_speech:
                            pre_roll.append(chunk)
                            if lvl > thresh:
                                hot_frames += 1
                                if hot_frames >= 3:
                                    in_speech = True
                                    self._in_speech = True
                                    silent_frames = 0
                                    seg_chunks = list(pre_roll)
                                    if callable(self._on_speech_state):
                                        self._on_speech_state(True, lvl)
                            else:
                                hot_frames = 0
                                noise_floor = noise_floor * 0.94 + lvl * 0.06
                        else:
                            seg_chunks.append(chunk)
                            if lvl > thresh * 0.72:
                                silent_frames = 0
                            else:
                                silent_frames += 1
                            dur_s = (len(seg_chunks) * _CHUNK_BYTES) / float(BYTES_PER_SEC)
                            if silent_frames >= 10 or dur_s >= 14.0:  # 500ms silence or 14s cap
                                pcm = b"".join(seg_chunks)
                                seg_chunks = []
                                in_speech = False
                                self._in_speech = False
                                hot_frames = 0
                                silent_frames = 0
                                if callable(self._on_speech_state):
                                    self._on_speech_state(False, 0.0)
                                seg_dur = round(len(pcm) / float(BYTES_PER_SEC), 2)
                                if seg_dur >= 0.35:
                                    wav = pcm16_to_wav(pcm)
                                    threading.Thread(
                                        target=self._on_segment,
                                        args=(wav, seg_dur),
                                        name="pilot-wake-segment",
                                        daemon=True,
                                    ).start()

                    if not self._stop_evt.is_set() and not self._should_pause():
                        hdr.dwBytesRecorded = 0
                        hdr.dwFlags &= ~_WHDR_DONE
                        winmm.waveInAddBuffer(hwi, ctypes.byref(hdr), hdr_size)
        except Exception as exc:
            logger.debug("WakeWordVadListener loop error: %s", exc)
        finally:
            if in_speech and callable(self._on_speech_state):
                try:
                    self._on_speech_state(False, 0.0)
                except Exception:
                    pass
            try:
                winmm.waveInReset(hwi)
            except Exception:
                pass
            for i in range(prepared):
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


class DesktopVoiceHub:
    """Coordinates J.A.R.V.I.S. LLM brain, real-time spoken progress, auto-VAD mic, wake word & global hotkey."""

    def __init__(self, state: Any) -> None:
        self.state = state
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.RLock()
        self._busy_transcribing = False
        self._conversation_until: float = 0.0
        self._voice_task_ids: set[int] = set()
        self._active_tasks: dict[int, tuple[str, float, float]] = {}  # lid -> (agent_label, started_at, last_hb_at)
        self._heartbeat_task: asyncio.Task[Any] | None = None
        self._last_result: dict[str, Any] = {}
        self._manual_source: str = "desktop"
        self.tts = LocalTtsEngine(
            voice_preset=str(getattr(state.cfg, "voice_preset", "jarvis") or "jarvis"),
            on_speaking_change=self._on_tts_speaking_change,
        )
        self.jarvis = JarvisBrain(
            state,
            on_speak=self._jarvis_speak,
            on_progress=self._jarvis_progress,
        )
        self.hotkey = GlobalHotkeyListener(on_trigger=self._on_global_hotkey)
        self.wake = WakeWordVadListener(
            on_segment=self._on_wake_segment,
            should_pause=self._should_pause_wake,
            on_speech_state=self._on_wake_speech_state,
        )
        self.state.bus.add_listener(self._on_bus_event)

    def _honorific(self) -> str:
        return str(getattr(self.state.cfg, "voice_user_title", "先生") or "先生").strip()

    def _jarvis_speak(self, text: str) -> None:
        if bool(getattr(self.state.cfg, "voice_tts_enabled", True)):
            self.tts.speak(text)

    def _jarvis_progress(self, text: str) -> None:
        if (
            bool(getattr(self.state.cfg, "voice_tts_enabled", True))
            and bool(getattr(self.state.cfg, "voice_progress_broadcast", True))
        ):
            self.tts.announce_progress(text)

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        if bool(getattr(self.state.cfg, "voice_global_hotkey_enabled", True)):
            self.hotkey.start()
        if bool(getattr(self.state.cfg, "voice_tts_enabled", True)):
            self.tts.prewarm()
        if bool(getattr(self.state.cfg, "voice_wake_enabled", False)) and not self.state.stop_gate.is_stopped:
            self.wake.start()
        try:
            loop.create_task(self.jarvis.prewarm(), name="jarvis-prewarm")
            self._heartbeat_task = loop.create_task(self._progress_heartbeat_loop(), name="jarvis-progress-hb")
        except Exception:
            pass

    def shutdown(self) -> None:
        if self._heartbeat_task is not None and not self._heartbeat_task.done():
            self._heartbeat_task.cancel()
        self.jarvis.cancel_timers()
        self.hotkey.stop()
        self.wake.stop()
        self.state.mic.cancel()
        self.tts.close()

    async def _progress_heartbeat_loop(self) -> None:
        """Periodically narrate elapsed progress for long-running background AI tasks (every ~18s)."""
        while True:
            await asyncio.sleep(4.0)
            if (
                self.state.stop_gate.is_stopped
                or not bool(getattr(self.state.cfg, "voice_tts_enabled", True))
                or not bool(getattr(self.state.cfg, "voice_progress_broadcast", True))
                or self.state.mic.is_recording
            ):
                continue
            now = time.monotonic()
            announce: str | None = None
            with self._lock:
                for lid, (ag, started_at, last_hb) in list(self._active_tasks.items()):
                    if now - last_hb >= 18.0:
                        elapsed_s = int(round(now - started_at))
                        self._active_tasks[lid] = (ag, started_at, now)
                        announce = f"{self._honorific()}，{ag} 仍在执行任务，已耗时 {elapsed_s} 秒。"
                        break
            if announce:
                self.tts.announce_progress(announce, min_interval_s=8.0)

    def _should_pause_wake(self) -> bool:
        return (
            self.state.stop_gate.is_stopped
            or self.state.mic.is_recording
            or self.tts.is_speaking
            or self._busy_transcribing
            or not bool(getattr(self.state.cfg, "voice_wake_enabled", False))
        )

    def _in_conversation_window(self) -> bool:
        return time.monotonic() < self._conversation_until

    def _refresh_conversation_window(self) -> None:
        sec = float(getattr(self.state.cfg, "voice_followup_seconds", 12.0) or 12.0)
        self._conversation_until = time.monotonic() + max(4.0, min(30.0, sec))

    def _on_tts_speaking_change(self, speaking: bool) -> None:
        if speaking:
            self.state.bus.publish("voice.state", state="speaking", actor="local-pc")
        else:
            if bool(getattr(self.state.cfg, "voice_wake_enabled", False)) and not self.state.stop_gate.is_stopped:
                self._refresh_conversation_window()
                self.state.bus.publish("voice.state", state="wake_followup", actor="local-pc")
            else:
                self.state.bus.publish("voice.state", state="idle", actor="local-pc")

    def _on_wake_speech_state(self, active: bool, _level: float) -> None:
        if active and self._in_conversation_window():
            self.state.bus.publish("voice.state", state="listening", actor="local-pc", source="wake")

    def _agent_spoken_name(self, raw_agent: Any) -> str:
        k = str(raw_agent or "AI").strip().lower()
        return {
            "codex": "Codex",
            "ollama": "本地模型",
            "doubao": "豆包",
            "dsh": "DeepSeek",
            "deepseek": "DeepSeek",
            "gemini": "Gemini",
            "workbuddy": "办公助手",
            "antigravity": "Antigravity",
            "freefall": "控屏引擎",
            "贾维斯": "贾维斯",
        }.get(k, str(raw_agent or "助手"))

    def _on_bus_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if event_type in ("stop.result", "estop.tripped"):
            self._conversation_until = 0.0
            with self._lock:
                self._active_tasks.clear()
            self.tts.stop()
            self.state.mic.cancel()
            return

        tts_on = bool(getattr(self.state.cfg, "voice_tts_enabled", True))
        prog_on = tts_on and bool(getattr(self.state.cfg, "voice_progress_broadcast", True))
        honorific = self._honorific()
        lid = payload.get("local_id")
        raw_ag = str(payload.get("agent") or "")
        ag_label = self._agent_spoken_name(raw_ag)
        is_jarvis = raw_ag == "贾维斯" or str(payload.get("provider") or "").startswith("jarvis:")

        if event_type in ("task.running", "task.queued"):
            if isinstance(lid, int):
                now = time.monotonic()
                with self._lock:
                    self._active_tasks[lid] = (ag_label, now, now)
            if prog_on and not is_jarvis and not self.state.mic.is_recording:
                st_txt = "已加入队列" if event_type == "task.queued" else "已开始处理"
                self.tts.announce_progress(f"{ag_label}{st_txt}，{honorific}。")
        elif event_type == "confirm.required":
            if prog_on:
                play_hud_chime("alert")
                self.tts.speak(f"{honorific}，有一项高风险操作等待您的确认。", clean=False)
        elif event_type == "worktree.merged":
            if prog_on:
                self.tts.announce_progress(f"隔离分支代码已安全合并到主分支，{honorific}。")
        elif event_type == "task.completed":
            if isinstance(lid, int):
                with self._lock:
                    self._active_tasks.pop(lid, None)
            was_voice = isinstance(lid, int) and lid in self._voice_task_ids
            if was_voice:
                self._voice_task_ids.discard(lid)
            if is_jarvis:
                return  # J.A.R.V.I.S. speaks its own crafted reply directly
            if tts_on and (was_voice or prog_on) and not self.state.mic.is_recording:
                rec = self.state.ledger.get_task(lid) if isinstance(lid, int) else None
                reply = str((rec or {}).get("reply") or "").strip()
                if was_voice and reply:
                    self.tts.speak(reply)
                elif reply:
                    brief = clean_text_for_tts(reply, max_chars=90)
                    self.tts.speak(f"{ag_label} 已完成，{honorific}。{brief}", clean=False)
                else:
                    self.tts.announce_progress(f"{ag_label} 任务已完成，{honorific}。")
        elif event_type == "task.relayed":
            if isinstance(lid, int):
                with self._lock:
                    self._active_tasks.pop(lid, None)
            was_voice = isinstance(lid, int) and lid in self._voice_task_ids
            if was_voice:
                self._voice_task_ids.discard(lid)
            if tts_on and (was_voice or prog_on) and not self.state.mic.is_recording:
                self.tts.announce_progress(f"已将指令投递到{ag_label}窗口，请查看屏幕，{honorific}。")
        elif event_type == "task.failed":
            if isinstance(lid, int):
                with self._lock:
                    self._active_tasks.pop(lid, None)
            if isinstance(lid, int):
                self._voice_task_ids.discard(lid)
            if prog_on and not is_jarvis and not self.state.mic.is_recording:
                self.tts.announce_progress(f"{honorific}，{ag_label} 执行失败，请查看详情。")

    def _on_mic_auto_stop(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        src = self._manual_source
        asyncio.run_coroutine_threadsafe(
            self.stop_manual_voice(
                cancel=False,
                resolve_intent=True,
                auto_execute=True,
                source=src,
            ),
            loop,
        )

    def _on_global_hotkey(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self.toggle_manual_voice(source="hotkey"), loop)

    def _on_wake_segment(self, wav_bytes: bytes, duration_s: float) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._process_wake_segment(wav_bytes, duration_s), loop)

    async def _transcribe_offline(self, wav_bytes: bytes) -> dict[str, Any]:
        res = await self.state.launcher.transcribe_wav(wav_bytes)
        if not res.get("ok") and self.state.asr.available():
            msg = str(res.get("message") or "")
            if "不可达" in msg or "尚未升级" in msg or not res.get("text"):
                res = await self.state.asr.transcribe_wav(wav_bytes)
        elif not res.get("ok") and not self.state.asr.available():
            res = {"ok": False, "text": "", "message": "本机未找到离线语音识别模型"}
        return res

    async def _process_wake_segment(self, wav_bytes: bytes, duration_s: float) -> None:
        if self._busy_transcribing or self.state.mic.is_recording or self.state.stop_gate.is_stopped:
            return
        self._busy_transcribing = True
        try:
            res = await self._transcribe_offline(wav_bytes)
            transcript = str(res.get("text") or "").strip()
            if not res.get("ok") or not transcript:
                if self._in_conversation_window():
                    self.state.bus.publish("voice.state", state="wake_followup", actor="local-pc")
                return

            woke, _rem = strip_wake_prefix(transcript)
            in_conv = self._in_conversation_window()
            if not woke and not in_conv:
                return

            result = await self.execute_transcript(
                transcript,
                source="wake",
                auto_execute=True,
                smart_route=bool(getattr(self.state.cfg, "voice_smart_route", True)),
            )
            if result.get("ok") and result.get("route_kind") not in ("end_conversation", "stop_takeover"):
                self._refresh_conversation_window()
        except Exception as exc:
            logger.debug("Wake segment processing error: %s", exc)
        finally:
            self._busy_transcribing = False

    def status(self) -> dict[str, Any]:
        mic_st = self.state.mic.status()
        in_conv = self._in_conversation_window() and self.wake.is_running
        return {
            **mic_st,
            "asr": self.state.asr_capabilities_snapshot(),
            "tts_enabled": bool(getattr(self.state.cfg, "voice_tts_enabled", True)),
            "tts_speaking": self.tts.is_speaking,
            "tts_voice": self.tts.voice_name,
            "tts_engine": self.tts.last_engine,
            "tts_last_error": self.tts.last_error,
            "voice_preset": self.tts.voice_preset,
            "voice_presets": [{"id": k, "label": v[1]} for k, v in VOICE_PRESETS.items()],
            "user_title": self._honorific(),
            "smart_route": bool(getattr(self.state.cfg, "voice_smart_route", True)),
            "progress_broadcast": bool(getattr(self.state.cfg, "voice_progress_broadcast", True)),
            "auto_vad_stop": bool(getattr(self.state.cfg, "voice_auto_vad_stop", True)),
            "wake_enabled": bool(getattr(self.state.cfg, "voice_wake_enabled", False)),
            "wake_running": self.wake.is_running,
            "in_conversation": in_conv,
            "conversation_remaining_s": round(max(0.0, self._conversation_until - time.monotonic()), 1) if in_conv else 0.0,
            "global_hotkey": self.hotkey.active_hotkey or "Alt+Space",
            "global_hotkey_enabled": bool(getattr(self.state.cfg, "voice_global_hotkey_enabled", True)),
            "last_result": self._last_result,
        }

    def configure(
        self,
        *,
        tts_enabled: bool | None = None,
        voice_preset: str | None = None,
        user_title: str | None = None,
        smart_route: bool | None = None,
        progress_broadcast: bool | None = None,
        auto_vad_stop: bool | None = None,
        wake_enabled: bool | None = None,
        global_hotkey_enabled: bool | None = None,
        followup_seconds: float | None = None,
    ) -> dict[str, Any]:
        from .config import save_config

        if voice_preset is not None:
            p = self.tts.set_voice_preset(voice_preset)
            self.state.cfg.voice_preset = p
            if bool(getattr(self.state.cfg, "voice_tts_enabled", True)):
                self.tts.prewarm()
        if user_title is not None and user_title.strip():
            self.state.cfg.voice_user_title = user_title.strip()[:12]
        if tts_enabled is not None:
            self.state.cfg.voice_tts_enabled = bool(tts_enabled)
            if not self.state.cfg.voice_tts_enabled:
                self.tts.stop()
            else:
                self.tts.prewarm()
        if smart_route is not None:
            self.state.cfg.voice_smart_route = bool(smart_route)
        if progress_broadcast is not None:
            self.state.cfg.voice_progress_broadcast = bool(progress_broadcast)
        if auto_vad_stop is not None:
            self.state.cfg.voice_auto_vad_stop = bool(auto_vad_stop)
        if followup_seconds is not None:
            self.state.cfg.voice_followup_seconds = max(4.0, min(30.0, float(followup_seconds)))
        if global_hotkey_enabled is not None:
            self.state.cfg.voice_global_hotkey_enabled = bool(global_hotkey_enabled)
            if self.state.cfg.voice_global_hotkey_enabled:
                self.hotkey.start()
            else:
                self.hotkey.stop()
        if wake_enabled is not None:
            want = bool(wake_enabled)
            self.state.cfg.voice_wake_enabled = want
            if want:
                if self.state.stop_gate.is_stopped:
                    self.state.cfg.voice_wake_enabled = False
                    raise RuntimeError("急停锁定中，请先恢复控制再开启语音唤醒")
                if not self.state.asr_capabilities_snapshot().get("pc_asr_ready"):
                    self.state.cfg.voice_wake_enabled = False
                    raise RuntimeError("未检测到本机离线语音模型，无法开启免按键唤醒")
                if not self.wake.start():
                    self.state.cfg.voice_wake_enabled = False
                    raise RuntimeError("未检测到可用电脑麦克风")
                self.state.bus.publish("voice.state", state="wake_armed", actor="local-pc")
            else:
                self._conversation_until = 0.0
                self.wake.stop()
                self.state.bus.publish("voice.state", state="idle", actor="local-pc")
        save_config(self.state.cfg, self.state.config_path)
        st = self.status()
        self.state.bus.publish(
            "voice.config",
            **{
                k: st[k]
                for k in (
                    "tts_enabled",
                    "voice_preset",
                    "smart_route",
                    "progress_broadcast",
                    "auto_vad_stop",
                    "wake_enabled",
                    "wake_running",
                    "global_hotkey",
                )
            },
        )
        return st

    async def start_manual_voice(self, *, source: str = "desktop", allow_auto_stop: bool | None = None) -> dict[str, Any]:
        try:
            self.state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise exc
        if not self.state.asr_capabilities_snapshot().get("pc_asr_ready"):
            raise RuntimeError("本机未就绪离线语音识别模型（SenseVoice）")
        self.tts.stop()
        self._manual_source = source
        if self.wake.is_running:
            self._busy_transcribing = True
            await asyncio.sleep(0.18)
            self._busy_transcribing = False
        use_vad_stop = (
            bool(getattr(self.state.cfg, "voice_auto_vad_stop", True))
            if allow_auto_stop is None
            else bool(allow_auto_stop)
        )
        if use_vad_stop and self._loop is not None:
            st = await asyncio.to_thread(
                self.state.mic.start,
                auto_stop_silence_s=0.55,
                no_speech_timeout_s=8.0,
                on_auto_stop=self._on_mic_auto_stop,
            )
        else:
            st = await asyncio.to_thread(self.state.mic.start)
        play_hud_chime("listen")
        self.state.bus.publish("voice.state", state="listening", actor="local-pc", source=source)
        return st

    async def stop_manual_voice(
        self,
        *,
        cancel: bool = False,
        resolve_intent: bool = True,
        auto_execute: bool = False,
        smart_route: bool | None = None,
        current_agent: str = "",
        source: str = "desktop",
    ) -> dict[str, Any]:
        if cancel:
            await asyncio.to_thread(self.state.mic.cancel)
            self.state.bus.publish("voice.state", state="idle", actor="local-pc")
            return {"ok": True, "cancelled": True, "text": ""}

        t0 = time.perf_counter()
        wav_bytes, duration_s = await asyncio.to_thread(self.state.mic.stop)
        if not wav_bytes or duration_s < 0.15:
            self.state.bus.publish("voice.state", state="idle", actor="local-pc")
            return {"ok": False, "text": "", "duration_s": duration_s, "message": "说话时间太短，请多说一会再松手"}

        self._busy_transcribing = True
        self.state.bus.publish("voice.state", state="transcribing", actor="local-pc")
        try:
            res = await self._transcribe_offline(wav_bytes)
        finally:
            self._busy_transcribing = False

        transcript = str(res.get("text") or "").strip()
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        self.state.telemetry.record_ms("voice_asr_ms", float(elapsed_ms), error=not bool(res.get("ok")))
        self.state.ledger.audit(
            actor="local-pc",
            action="pc_voice_transcribe",
            target=f"{source}/{len(wav_bytes)}B/{duration_s}s/{elapsed_ms}ms",
            outcome="ok" if res.get("ok") else "failed",
            source_ip="127.0.0.1",
            detail={"text": transcript[:120]},
        )
        if not res.get("ok") or not transcript:
            self.state.bus.publish("voice.state", state="idle", actor="local-pc")
            return {
                "ok": False,
                "text": "",
                "duration_s": duration_s,
                "elapsed_ms": elapsed_ms,
                "message": str(res.get("message") or "未听清，请靠近电脑麦克风再试一次"),
            }

        use_smart = bool(getattr(self.state.cfg, "voice_smart_route", True)) if smart_route is None else bool(smart_route)
        out = await self.execute_transcript(
            transcript,
            source=source,
            auto_execute=auto_execute,
            smart_route=use_smart if resolve_intent else False,
            current_agent=current_agent,
            duration_s=duration_s,
            elapsed_ms=elapsed_ms,
        )
        return out

    async def toggle_manual_voice(self, *, source: str = "hotkey") -> dict[str, Any]:
        """Single-button toggle used by Global Hotkey (`Alt+Space`) and Apple Dynamic Island."""
        if self.state.mic.is_recording:
            return await self.stop_manual_voice(
                cancel=False,
                resolve_intent=True,
                auto_execute=True,
                source=source,
            )
        try:
            st = await self.start_manual_voice(source=source)
            return {"ok": True, "action": "started", **st}
        except Exception as exc:
            self.state.bus.publish("voice.result", ok=False, summary=str(exc), source=source)
            return {"ok": False, "message": str(exc)}

    async def execute_transcript(
        self,
        transcript: str,
        *,
        source: str = "desktop",
        auto_execute: bool = True,
        smart_route: bool = True,
        current_agent: str = "",
        duration_s: float = 0.0,
        elapsed_ms: int = 0,
    ) -> dict[str, Any]:
        if not self.state._cached_wake_apps:
            await self.state.refresh_caches_once()
        tools = self.state.agents.list_agents(wake_apps=self.state._cached_wake_apps)
        roles = self.state.orca.role_map(tools)
        sel = self.state.orca.get_selection("local-pc", tools, default_agent=self.state.cfg.default_agent)
        eff_agent = current_agent or str(sel.get("selected_agent") or self.state.cfg.default_agent)

        route = plan_smart_voice_route(
            transcript,
            tools,
            roles,
            launcher_dir=Path(self.state.cfg.launcher_dir),
            current_agent=eff_agent,
            smart_route=smart_route,
        )
        rkind = str(route.get("kind") or "normal")
        tts_on = bool(getattr(self.state.cfg, "voice_tts_enabled", True))
        executed = False
        exec_message = str(route.get("reason") or "")
        created_task: dict[str, Any] | None = None
        pc_cmd_result: dict[str, Any] | None = None

        if rkind == "wake_only":
            self._refresh_conversation_window()
            executed = True
            self.state.bus.publish("voice.state", state="wake_followup", actor="local-pc")
            if tts_on:
                self.tts.speak(f"我在，{self._honorific()}，请讲。", clean=False)
        elif rkind == "end_conversation":
            self._conversation_until = 0.0
            executed = True
            self.state.bus.publish("voice.state", state="idle", actor="local-pc")
            if tts_on:
                self.tts.speak(f"好的，有需要随时叫我，{self._honorific()}。", clean=False)
        elif rkind == "stop_takeover" and auto_execute:
            self._conversation_until = 0.0
            self.tts.stop()
            await self.state.agents.emergency_stop_all(actor="local-pc", source_ip="127.0.0.1")
            executed = True
            exec_message = "已通过语音触发全局急停"
        elif rkind == "switch_agent" and route.get("target_agent") and auto_execute:
            ok_sw, _code, _pl = self.state.orca.select_agent("local-pc", str(route["target_agent"]), tools=tools)
            if ok_sw:
                executed = True
                tname = str(route.get("target_name") or route["target_agent"])
                self.state.bus.publish("session.agent_selected", selected_agent=route["target_agent"], short_name=tname, model_label="")
                if tts_on:
                    self.tts.speak(f"已为您切换到{tname}，{self._honorific()}。", clean=False)
        elif smart_route and auto_execute:
            _woke, clean_for_jarvis = strip_wake_prefix(transcript)
            jarvis_input = clean_for_jarvis if _woke and clean_for_jarvis else transcript

            # 0-LLM Sub-10ms Reflex Layer: real-time game controls, keys, mouse & instant desktop/media!
            reflex = parse_fast_reflex_action(jarvis_input)
            if reflex is not None:
                try:
                    gen = self.state.stop_gate.snapshot()
                    m_res = await asyncio.to_thread(
                        execute_input_macro,
                        reflex["steps"],
                        injector=self.state.executor.injector,
                        stop_gate=self.state.stop_gate,
                        generation=gen,
                    )
                    executed = bool(m_res.get("ok"))
                    rkind = "game_reflex"
                    route["kind"] = "game_reflex"
                    route["reason"] = f"极速直控 → {reflex['label']}"
                    exec_message = str(m_res.get("summary") or reflex["label"])
                    if executed:
                        self.state.power.touch()
                        self.state.brain.request_immediate_frame(from_input=True)
                        play_hud_chime(str(reflex.get("chime") or "done"))
                except ControlLockedError as exc:
                    exec_message = str(exc)
            elif rkind == "instant_desktop" and route.get("desktop_plan"):
                try:
                    gen = self.state.stop_gate.snapshot()
                    committed = await asyncio.to_thread(
                        execute_instant_desktop_action,
                        route["desktop_plan"],
                        stop_gate=self.state.stop_gate,
                        generation=gen,
                    )
                    executed = committed
                    exec_message = str(route["desktop_plan"].get("reply") or route.get("reason") or "已执行")
                    if committed:
                        self.state.power.touch()
                        self.state.brain.request_immediate_frame(from_input=True)
                        if tts_on and route.get("spoken_ack"):
                            self.tts.speak(str(route["spoken_ack"]), clean=False)
                        else:
                            play_hud_chime("done")
                except ControlLockedError as exc:
                    exec_message = str(exc)
            elif rkind == "builtin_pc_cmd":
                cmd_text = str(route.get("payload") or "").strip()
                if cmd_text and classify_command(cmd_text).level == "low":
                    try:
                        gen = self.state.stop_gate.snapshot()
                        builtin = await asyncio.to_thread(
                            execute_builtin_voice_command,
                            cmd_text,
                            injector=self.state.executor.injector,
                            stop_gate=self.state.stop_gate,
                            generation=gen,
                            launcher_dir=Path(self.state.cfg.launcher_dir),
                            allow_high_risk=False,
                        )
                        if builtin is not None:
                            pc_cmd_result = builtin
                            executed = bool(builtin.get("ok"))
                            exec_message = str(builtin.get("message") or "已执行")
                            if executed:
                                self.state.power.touch()
                                self.state.brain.request_immediate_frame(from_input=True)
                                play_hud_chime("done")
                    except ControlLockedError as exc:
                        exec_message = str(exc)
            else:
                # Primary J.A.R.V.I.S. autonomous LLM brain (~200-450ms warm on RTX 4060!)
                jres = await self.jarvis.process(jarvis_input, tools=tools)
                if jres.get("ok"):
                    executed = True
                    reply_txt = str(jres.get("reply") or "").strip()
                    trace = jres.get("tool_trace") or []
                    rkind = "jarvis"
                    route["kind"] = "jarvis"
                    route["target_agent"] = "ollama"
                    route["target_name"] = "贾维斯"
                    route["reason"] = (
                        " · ".join(str(x.get("label") or "").replace("正在", "已") for x in trace[:2])
                        if trace
                        else "贾维斯已回复"
                    )
                    exec_message = reply_txt[:80] or route["reason"]
                    if tts_on and reply_txt:
                        self.tts.speak(reply_txt)
                    elif trace:
                        play_hud_chime("done")
                else:
                    exec_message = str(jres.get("error") or "贾维斯大脑暂不可用")
        elif rkind == "instant_desktop" and route.get("desktop_plan") and auto_execute:
            try:
                gen = self.state.stop_gate.snapshot()
                committed = await asyncio.to_thread(
                    execute_instant_desktop_action,
                    route["desktop_plan"],
                    stop_gate=self.state.stop_gate,
                    generation=gen,
                )
                executed = committed
                exec_message = str(route["desktop_plan"].get("reply") or route.get("reason") or "已执行")
                if committed:
                    self.state.ledger.audit(actor="local-pc", action="voice_instant_desktop", target=transcript[:80], outcome="ok", source_ip="127.0.0.1")
                    if tts_on and route.get("spoken_ack"):
                        self.tts.speak(str(route["spoken_ack"]), clean=False)
            except ControlLockedError as exc:
                exec_message = str(exc)
        elif rkind == "builtin_pc_cmd":
            cmd_text = str(route.get("payload") or "").strip()
            if cmd_text:
                risk = classify_command(cmd_text)
                if risk.level == "low":
                    try:
                        gen = self.state.stop_gate.snapshot()
                        builtin = await asyncio.to_thread(
                            execute_builtin_voice_command,
                            cmd_text,
                            injector=self.state.executor.injector,
                            stop_gate=self.state.stop_gate,
                            generation=gen,
                            launcher_dir=Path(self.state.cfg.launcher_dir),
                            allow_high_risk=False,
                        )
                        if builtin is not None:
                            pc_cmd_result = builtin
                            executed = bool(builtin.get("ok"))
                            exec_message = str(builtin.get("message") or "已执行电脑指令")
                            if executed and tts_on:
                                self.tts.speak(exec_message, clean=False)
                    except ControlLockedError as exc:
                        pc_cmd_result = {"ok": False, "message": str(exc)}
                        exec_message = str(exc)
        elif rkind in ("delegate_ai", "normal") and auto_execute:
            target_id = str(route.get("target_agent") or eff_agent)
            prompt = str(route.get("payload") or transcript).strip()
            if target_id and prompt:
                try:
                    self.state.stop_gate.snapshot()
                    rec = await self.state.agents.submit(
                        target_id,
                        prompt,
                        actor="local-pc",
                        source_ip="127.0.0.1",
                    )
                    created_task = rec
                    executed = True
                    lid = rec.get("local_id")
                    if isinstance(lid, int):
                        self._voice_task_ids.add(lid)
                        if rec.get("state") == "done" and rec.get("reply") and tts_on:
                            self._voice_task_ids.discard(lid)
                            self.tts.speak(str(rec["reply"]))
                except Exception as exc:
                    exec_message = str(exc)

        if not self.tts.is_speaking and rkind not in ("wake_only", "delegate_ai", "normal", "jarvis"):
            self.state.bus.publish("voice.state", state="idle", actor="local-pc")
        elif rkind in ("delegate_ai", "normal", "jarvis") and not executed:
            self.state.bus.publish("voice.state", state="idle", actor="local-pc")

        result_payload = {
            "ok": True,
            "text": transcript,
            "duration_s": duration_s,
            "elapsed_ms": elapsed_ms,
            "source": source,
            "route_kind": rkind,
            "route": {
                "kind": rkind,
                "target_agent": route.get("target_agent", ""),
                "target_name": route.get("target_name", ""),
                "payload": route.get("payload", transcript),
                "reason": route.get("reason", ""),
            },
            "intent": route.get("intent") or {"kind": "normal", "payload": transcript},
            "executed": executed,
            "exec_message": exec_message,
            "task": created_task,
            "pc_command_result": pc_cmd_result,
        }
        self._last_result = {
            "text": transcript[:80],
            "route_kind": rkind,
            "reason": route.get("reason", ""),
            "target_agent": route.get("target_agent", ""),
            "executed": executed,
            "ts": round(time.time(), 1),
        }
        self.state.bus.publish(
            "voice.result",
            ok=True,
            text=transcript[:80],
            route_kind=rkind,
            target_agent=route.get("target_agent", ""),
            target_name=route.get("target_name", ""),
            reason=route.get("reason", ""),
            executed=executed,
            exec_message=exec_message[:80],
            source=source,
        )
        return result_payload
