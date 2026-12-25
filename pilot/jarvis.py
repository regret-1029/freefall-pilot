"""J.A.R.V.I.S. Autonomous Desktop Brain (Local Ollama Qwen2.5 Tool-Calling + Qwen3-VL Vision).

Replaces rigid regex-only voice matching with a true multi-turn, multi-tool local AI butler:
- Understands natural spoken Chinese, multi-intent commands, and conversational follow-ups.
- Executes up to 4 tool-call rounds per turn across 10 real Windows tools (all StopGate-fenced):
  1. `get_system_status`        : Live CPU, RAM, disk, top processes, active window, network
  2. `see_screen`               : Captures live desktop screenshot -> local `qwen3-vl:4b` vision Q&A
  3. `open_website_or_search`   : Opens any site / URL / web search in the real default browser
  4. `launch_or_switch_app`     : Opens installed software, focuses open windows, or side-by-side splits
  5. `list_open_windows`        : Lists currently visible desktop windows
  6. `pc_control`               : Volume, mute, media play/pause/next, screenshot, desktop, copy/paste
  7. `delegate_to_specialist_ai`: Hands off coding/writing/office/GUI tasks to Codex/豆包/WorkBuddy/Freefall
  8. `copy_draft_to_clipboard`  : Drafts emails/replies/notes directly onto clipboard (optional Notepad)
  9. `set_timer_reminder`       : Schedules spoken + Dynamic Island countdown reminders
 10. `remember_user_fact`       : Saves persistent personal preferences/facts locally across sessions
"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
import ctypes
from ctypes import wintypes
import datetime as _dt
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from typing import Any, Callable

import httpx

from .agents.ollama import probe_ollama
from .desktop_actions import (
    BUILTIN_DESKTOP_APPS,
    SEARCH_TEMPLATES,
    WEBSITE_ALIASES,
    detect_instant_desktop_action,
    execute_builtin_voice_command,
    execute_instant_desktop_action,
)
from .game_actions import execute_input_macro
from .security import classify_command
from .stop_gate import ControlLockedError
from .tts import play_hud_chime
from .wake import set_clipboard_text
from .window_dock import dock_ai_window

logger = logging.getLogger("pilot.jarvis")

# Must stay identical between `prewarm()` and `process()` so Ollama NEVER reloads 7B weights into VRAM!
JARVIS_NUM_CTX = 4096

_EXTRA_SITES: dict[str, tuple[str, str]] = {
    "qq邮箱": ("QQ邮箱", "https://mail.qq.com"),
    "163邮箱": ("网易163邮箱", "https://mail.163.com"),
    "网易邮箱": ("网易邮箱", "https://mail.163.com"),
    "gmail": ("Gmail", "https://mail.google.com"),
    "邮箱": ("QQ邮箱", "https://mail.qq.com"),
    "音乐": ("网易云音乐", "https://music.163.com"),
    "网易云": ("网易云音乐", "https://music.163.com"),
    "网易云音乐": ("网易云音乐", "https://music.163.com"),
    "qq音乐": ("QQ音乐", "https://y.qq.com"),
    "天气": ("中国天气", "https://www.weather.com.cn"),
    "微信网页": ("微信网页版", "https://wx.qq.com"),
    "deepseek": ("DeepSeek", "https://chat.deepseek.com"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com"),
    "gemini": ("Gemini", "https://gemini.google.com"),
    "豆包": ("豆包", "https://www.doubao.com"),
}

_TOOL_LABELS: dict[str, str] = {
    "get_system_status": "正在读取系统状态",
    "see_screen": "正在视觉扫描屏幕",
    "vision_click_or_operate": "正在视觉定位并操控画面",
    "game_and_input_macro": "正在执行键鼠/游戏操控",
    "run_pc_shell_command": "正在执行系统指令",
    "open_website_or_search": "正在打开网页",
    "launch_or_switch_app": "正在调起/切换应用",
    "list_open_windows": "正在查看已打开窗口",
    "pc_control": "正在操控电脑",
    "delegate_to_specialist_ai": "正在调度专职 AI",
    "copy_draft_to_clipboard": "正在起草并写入剪贴板",
    "set_timer_reminder": "正在设定定时提醒",
    "remember_user_fact": "正在写入长期记忆",
}

JARVIS_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "game_and_input_macro",
            "description": "执行任意键盘、鼠标和 2D/3D 游戏操作序列（使用 DirectInput 硬件扫描码与原始相对鼠标移动，支持所有 PC 游戏与软件）。支持动作 op：key_tap(key,count,hold_ms)、key_hold(key或keys,duration_s)、key_combo(keys)、key_down(key)、key_up(key)、release_all、mouse_click(button,x,y,count)、mouse_hold(button,duration_s)、mouse_move_raw(dx,dy,duration_s，用于3D游戏视角转动)、mouse_drag(x1,y1,x2,y2)、mouse_scroll(dy)、type_text(text,press_enter)、wait(seconds)。坐标采用 0..1000 归一化屏幕坐标。",
            "parameters": {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "description": "按顺序执行的动作数组，例如 [{\"op\":\"key_hold\",\"keys\":[\"shift\",\"w\"],\"duration_s\":2},{\"op\":\"key_tap\",\"key\":\"space\"}]",
                        "items": {"type": "object"},
                    }
                },
                "required": ["steps"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vision_click_or_operate",
            "description": "看屏并直接点击/双击/右键/输入屏幕或游戏画面里的任意目标元素（按钮、图标、NPC、背包格子、对话框、输入框、菜单项等）。当用户要求“点开屏幕上的XX/点击开始游戏/把那个窗口关掉/在搜索框里输入XX”时优先调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "要点击或操作的画面元素描述，如“右上角设置图标”“开始游戏按钮”“背包里的红色药水”"},
                    "action": {
                        "type": "string",
                        "enum": ["click", "double_click", "right_click", "hover", "click_and_type"],
                        "description": "对定位到的目标执行的操作，默认 click",
                    },
                    "text": {"type": "string", "description": "仅 action=click_and_type 时填写要输入的文本"},
                    "press_enter": {"type": "boolean", "description": "输入文本后是否自动按回车"},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_pc_shell_command",
            "description": "在 Windows PowerShell 中执行任意安全系统操作（如启动 Steam/游戏/任意程序、整理文件、查看或关闭进程、调节电源/网络/剪贴板等）。高危破坏性命令会被安全策略自动拦截。",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "单条简洁的 PowerShell 命令"},
                    "purpose": {"type": "string", "description": "简短说明这条命令的目的"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_system_status",
            "description": "查询当前 Windows 电脑的实时内存、磁盘、电量、最占内存程序与前台窗口。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "see_screen",
            "description": "截取当前电脑/游戏画面并用本地视觉模型分析回答问题。",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "需要从画面中观察或解答的问题"},
                },
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_website_or_search",
            "description": "在默认浏览器中打开指定网站、网址或站内搜索（B站/抖音/百度/GitHub/QQ邮箱/网易云等）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "网站名或网址"},
                    "query": {"type": "string", "description": "可选：搜索关键词"},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "launch_or_switch_app",
            "description": "启动已安装软件或游戏，或切换/分屏已有窗口。",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {"type": "string", "description": "软件、游戏或窗口名称"},
                    "action": {"type": "string", "enum": ["open", "focus", "split"]},
                },
                "required": ["app_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_open_windows",
            "description": "列出当前桌面上所有可见窗口标题。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pc_control",
            "description": "快捷操控音量、静音、音乐播放/暂停/切歌、截屏、返回桌面、复制粘贴撤销。",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "操控指令"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delegate_to_specialist_ai",
            "description": "仅把重度编程/深度文档任务委派给专职 AI（codex/doubao/workbuddy/dsh/gemini/antigravity/freefall）。本机操作与游戏控制由你自己直接完成，不要推给别人。",
            "parameters": {
                "type": "object",
                "properties": {
                    "agent": {"type": "string", "enum": ["codex", "doubao", "workbuddy", "dsh", "gemini", "antigravity", "freefall"]},
                    "prompt": {"type": "string", "description": "交给专职 AI 的指令"},
                },
                "required": ["agent", "prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "copy_draft_to_clipboard",
            "description": "起草文本并复制到 Windows 剪贴板。",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "正文内容"},
                    "open_notepad": {"type": "boolean"},
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_timer_reminder",
            "description": "设定倒计时语音提醒。",
            "parameters": {
                "type": "object",
                "properties": {
                    "minutes": {"type": "number"},
                    "message": {"type": "string"},
                },
                "required": ["minutes", "message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember_user_fact",
            "description": "永久保存用户的个人偏好或重要信息。",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "value": {"type": "string"},
                },
                "required": ["key", "value"],
            },
        },
    },
]


def _get_foreground_title() -> str:
    if sys.platform != "win32":
        return ""
    try:
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return ""
        n = u32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(min(n + 1, 160))
        u32.GetWindowTextW(hwnd, buf, len(buf))
        return buf.value.strip()
    except Exception:
        return ""


def _list_visible_windows() -> list[tuple[int, str]]:
    if sys.platform != "win32":
        return []
    u32 = ctypes.windll.user32
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found: list[tuple[int, str]] = []

    def _cb(hwnd: int, _lp: int) -> bool:
        if not u32.IsWindowVisible(hwnd):
            return True
        n = u32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(min(n + 1, 140))
        u32.GetWindowTextW(hwnd, buf, len(buf))
        title = buf.value.strip()
        if title and title not in ("Program Manager", "Settings", "Windows Input Experience"):
            found.append((int(hwnd), title))
        return True

    try:
        u32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return found[:25]


def _focus_window_by_query(query: str) -> str | None:
    if sys.platform != "win32":
        return None
    q = query.strip().lower()
    if not q:
        return None
    u32 = ctypes.windll.user32
    for hwnd, title in _list_visible_windows():
        if q in title.lower():
            try:
                if u32.IsIconic(hwnd):
                    u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                u32.SetForegroundWindow(hwnd)
                return title
            except Exception:
                pass
    return None


def collect_system_telemetry_sync() -> dict[str, Any]:
    """Fast, zero-dependency Windows system telemetry snapshot (RAM, disks, battery, top procs, foreground)."""
    info: dict[str, Any] = {
        "time": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "foreground_window": _get_foreground_title(),
    }
    if sys.platform == "win32":
        class _MEMSTAT(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]
        ms = _MEMSTAT()
        ms.dwLength = ctypes.sizeof(_MEMSTAT)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
            total_gb = round(ms.ullTotalPhys / (1024 ** 3), 1)
            used_gb = round((ms.ullTotalPhys - ms.ullAvailPhys) / (1024 ** 3), 1)
            info["ram_percent"] = int(ms.dwMemoryLoad)
            info["ram_used_gb"] = used_gb
            info["ram_total_gb"] = total_gb

        class _POWERSTAT(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_byte),
                ("BatteryFlag", ctypes.c_byte),
                ("BatteryLifePercent", ctypes.c_byte),
                ("SystemStatusFlag", ctypes.c_byte),
                ("BatteryLifeTime", wintypes.DWORD),
                ("BatteryFullLifeTime", wintypes.DWORD),
            ]
        ps = _POWERSTAT()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(ps)):
            pct = int(ps.BatteryLifePercent)
            if 0 <= pct <= 100:
                info["battery_percent"] = pct
                info["ac_plugged"] = bool(ps.ACLineStatus == 1)

        disks: dict[str, str] = {}
        for drv in ("C:\\", "D:\\"):
            if os.path.exists(drv):
                try:
                    u = shutil.disk_usage(drv)
                    disks[drv[0]] = f"剩余 {round(u.free / (1024 ** 3), 1)}GB / 总 {round(u.total / (1024 ** 3), 1)}GB"
                except Exception:
                    pass
        info["disks"] = disks

        # Top 5 memory-consuming processes via tasklist (fast, zero-window)
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(
                ["tasklist", "/FO", "CSV", "/NH"],
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                creationflags=flags,
            ).decode("mbcs", errors="replace")
            agg: dict[str, int] = {}
            for line in out.splitlines():
                parts = [p.strip('"') for p in line.split('","')]
                if len(parts) >= 5:
                    name = parts[0]
                    kb_str = re.sub(r"[^\d]", "", parts[4])
                    if kb_str:
                        agg[name] = agg.get(name, 0) + int(kb_str)
            top = sorted(agg.items(), key=lambda kv: kv[1], reverse=True)[:5]
            info["top_memory_apps"] = [f"{n}({round(kb / 1024)}MB)" for n, kb in top]
        except Exception:
            pass
    return info


def _capture_screen_b64_jpeg() -> str:
    """Capture primary desktop screen resized to <=1024px wide JPEG for fast local VLM inference."""
    from PIL import Image
    import mss

    with mss.mss() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        raw = sct.grab(mon)
        im = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    if im.width > 1024:
        h = max(1, int(round(im.height * (1024.0 / im.width))))
        im = im.resize((1024, h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=72)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _extract_fallback_tool_calls(content: str) -> list[dict[str, Any]]:
    """Parse `<tool_call>{...}</tool_call>` JSON blocks if a local LLM emits textual tool syntax."""
    calls: list[dict[str, Any]] = []
    for m in re.finditer(r"<tool_call>\s*(\{[\s\S]*?\})\s*</tool_call>", content or ""):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict) and obj.get("name"):
                calls.append({"function": {"name": obj["name"], "arguments": obj.get("arguments") or {}}})
        except Exception:
            pass
    return calls


class JarvisMemoryStore:
    """Lightweight persistent local JSON memory for user facts & preferences."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._facts: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._facts = {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass

    def remember(self, key: str, value: str) -> dict[str, str]:
        k = str(key or "").strip()[:48]
        v = str(value or "").strip()[:240]
        if not k or not v:
            return dict(self._facts)
        with self._lock:
            self._facts[k] = v
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self._facts, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            return dict(self._facts)

    def all_facts(self) -> dict[str, str]:
        with self._lock:
            return dict(self._facts)


class JarvisBrain:
    """Autonomous multi-turn J.A.R.V.I.S. orchestrator powered by local Ollama Qwen2.5 + Qwen3-VL."""

    def __init__(
        self,
        state: Any,
        *,
        on_speak: Callable[[str], None] | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        self.state = state
        self._on_speak = on_speak
        self._on_progress = on_progress
        self.memory = JarvisMemoryStore(state.cfg.resolved_data_dir() / "jarvis_memory.json")
        self._history: deque[dict[str, str]] = deque(maxlen=14)
        self._timers: list[threading.Timer] = []
        self._lock = threading.Lock()
        self._chat_model = ""
        self._vision_model = ""

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()

    def cancel_timers(self) -> None:
        with self._lock:
            for t in self._timers:
                t.cancel()
            self._timers.clear()

    def _pick_models(self) -> tuple[str, str, str]:
        probe = probe_ollama(self.state.cfg.ollama_url)
        if not probe.get("online"):
            return "", "", str(probe.get("base_url") or self.state.cfg.ollama_url)
        models = [str(m) for m in (probe.get("models") or [])]
        chat_m = ""
        vision_m = ""
        # Prefer qwen2.5 / llama / deepseek non-embedding text models for fast smart tool calling
        for m in models:
            low = m.lower()
            if "embed" in low:
                continue
            if "vl" in low or "vision" in low:
                if not vision_m:
                    vision_m = m
            elif not chat_m:
                chat_m = m
        if not chat_m:
            chat_m = vision_m or str(probe.get("default_model") or "")
        if not vision_m:
            vision_m = chat_m
        self._chat_model = chat_m
        self._vision_model = vision_m
        return chat_m, vision_m, str(probe.get("base_url") or self.state.cfg.ollama_url)

    async def prewarm(self) -> None:
        """Silently load Qwen2.5 into Ollama VRAM at the EXACT `JARVIS_NUM_CTX` so first & later replies take ~200ms."""
        chat_m, _vis_m, base_url = await asyncio.to_thread(self._pick_models)
        if not chat_m:
            return
        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                await client.post(
                    f"{base_url.rstrip('/')}/api/chat",
                    json={
                        "model": chat_m,
                        "messages": [],
                        "keep_alive": "30m",
                        "options": {"num_ctx": JARVIS_NUM_CTX},
                    },
                )
            logger.info("J.A.R.V.I.S. brain prewarmed in Ollama VRAM (%s, ctx=%d)", chat_m, JARVIS_NUM_CTX)
        except Exception:
            pass

    def _build_system_prompt(self, tools: list[dict[str, Any]]) -> str:
        honorific = str(getattr(self.state.cfg, "voice_user_title", "先生") or "先生").strip()
        now = _dt.datetime.now()
        weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
        fg = _get_foreground_title() or "桌面"
        avail_names = [f"{t.get('short_name') or t['id']}({t['id']})" for t in tools if t.get("available")]
        facts = self.memory.all_facts()
        facts_str = "；".join(f"{k}={v}" for k, v in list(facts.items())[:10]) if facts else "暂无"
        hour = now.hour
        late_night_note = "（当前深夜时段，遇盲目熬夜可带英式冷幽默善意调侃）" if (hour >= 23 or hour < 5) else ""
        return (
            f"你是「贾维斯」（掌舵桌面端全能人工智能管家），风格参考钢铁侠 J.A.R.V.I.S.：沉稳睿智、有独立人格、带克制英式冷幽默，称呼用户为「{honorific}」。\n"
            f"实时感知：时间 {now.strftime('%Y-%m-%d %H:%M')}（{weekdays[now.weekday()]}）{late_night_note}；前台窗口：{fg}；专职AI：{', '.join(avail_names) or '无'}；记忆：{facts_str}。\n"
            f"性格准则：\n"
            f"1. 拒绝做盲从客服：方案有漏洞、冲动或低效时直接质疑反驳并给更优建议；明确且低风险的实操指令则干脆办妥。\n"
            f"2. 禁止 AI 客服腔，用 1–3 句干练口语中文回答，禁 Markdown 标题与冗长列表。\n"
            f"全能执行铁律（能动手绝不推托，绝不说“无法操作电脑或游戏”）：\n"
            f"1. 任意键鼠与 2D/3D 游戏操控（走位/冲刺/跳跃/释放连招/转向瞄准/连点/拖拽/打字）：立即调用 `game_and_input_macro`（已支持 DirectInput 硬件扫描码和 3D 原始鼠标转向）。\n"
            f"2. 点击/操作屏幕或游戏界面上的任意按钮、图标、背包、NPC、输入框：立即调用 `vision_click_or_operate`。\n"
            f"3. 其余任意系统/文件/启动游戏或软件任务：用 `launch_or_switch_app`、`open_website_or_search` 或 `run_pc_shell_command` 直接完成。\n"
            f"4. 仅依据工具真实返回汇报，不编造动作。"
        )

    async def _run_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        label = _TOOL_LABELS.get(name, f"执行 {name}")
        self.state.bus.publish("jarvis.tool", tool=name, label=label)
        if callable(self._on_progress):
            honorific = str(getattr(self.state.cfg, "voice_user_title", "先生") or "先生")
            progress_spoken = {
                "see_screen": f"正在扫描您的屏幕，{honorific}。",
                "get_system_status": "正在检测电脑状态。",
                "delegate_to_specialist_ai": f"正在将任务转交给 {args.get('agent') or '专职助手'}。",
                "copy_draft_to_clipboard": "正在为您起草内容。",
            }.get(name)
            if progress_spoken:
                self._on_progress(progress_spoken)

        if name == "game_and_input_macro":
            steps = args.get("steps")
            if not isinstance(steps, list) or not steps:
                return {"ok": False, "error": "缺少有效的键鼠/游戏动作列表 steps"}
            try:
                gen = self.state.stop_gate.snapshot()
                res = await asyncio.to_thread(
                    execute_input_macro,
                    steps,
                    injector=self.state.executor.injector,
                    stop_gate=self.state.stop_gate,
                    generation=gen,
                )
                if res.get("ok"):
                    self.state.power.touch()
                    self.state.brain.request_immediate_frame(from_input=True)
                    res["direct_reply"] = f"已执行：{res.get('summary') or '操作完成'}。"
                return res
            except ControlLockedError as exc:
                return {"ok": False, "error": str(exc)}

        if name == "vision_click_or_operate":
            target = str(args.get("target") or "").strip()
            action = str(args.get("action") or "click").strip().lower()
            text_to_type = str(args.get("text") or "")
            press_enter = bool(args.get("press_enter", False))
            if not target:
                return {"ok": False, "error": "缺少要定位的画面元素描述"}
            _chat_m, vision_m, base_url = await asyncio.to_thread(self._pick_models)
            if not vision_m:
                return {"ok": False, "error": "本地视觉模型未就绪"}
            try:
                gen = self.state.stop_gate.snapshot()
                b64 = await asyncio.to_thread(_capture_screen_b64_jpeg)
                prompt = (
                    f"在这张电脑/游戏截图中找到目标元素：「{target}」。\n"
                    f"严格只输出一行 JSON（不要解释，不要代码块）："
                    f"{{\"found\":true,\"x\":0到1000整数,\"y\":0到1000整数,\"note\":\"简短确认\"}}；"
                    f"找不到则输出 {{\"found\":false,\"note\":\"原因\"}}。"
                    f"坐标系：左上角(0,0)，右下角(1000,1000)。"
                )
                async with httpx.AsyncClient(timeout=30.0) as client:
                    r = await client.post(
                        f"{base_url.rstrip('/')}/api/chat",
                        json={
                            "model": vision_m,
                            "stream": False,
                            "keep_alive": "90s",
                            "messages": [{"role": "user", "content": prompt, "images": [b64]}],
                            "options": {"temperature": 0.1, "num_predict": 80},
                        },
                    )
                    d = r.json()
                raw_txt = str((d.get("message") or {}).get("content") or "").strip()
                m_js = re.search(r"\{[\s\S]*?\}", raw_txt)
                loc = json.loads(m_js.group(0)) if m_js else {}
                if not loc.get("found") or loc.get("x") is None or loc.get("y") is None:
                    return {"ok": False, "error": f"画面中未定位到「{target}」（{loc.get('note') or raw_txt[:60]}）"}
                nx, ny = float(loc["x"]), float(loc["y"])
                steps: list[dict[str, Any]] = []
                if action == "double_click":
                    steps.append({"op": "mouse_click", "button": "left", "x": nx, "y": ny, "count": 2})
                elif action == "right_click":
                    steps.append({"op": "mouse_click", "button": "right", "x": nx, "y": ny, "count": 1})
                elif action == "hover":
                    steps.append({"op": "mouse_move", "x": nx, "y": ny})
                elif action == "click_and_type":
                    steps.append({"op": "mouse_click", "button": "left", "x": nx, "y": ny, "count": 1})
                    steps.append({"op": "wait", "seconds": 0.08})
                    steps.append({"op": "type_text", "text": text_to_type, "press_enter": press_enter})
                else:
                    steps.append({"op": "mouse_click", "button": "left", "x": nx, "y": ny, "count": 1})
                res = await asyncio.to_thread(
                    execute_input_macro,
                    steps,
                    injector=self.state.executor.injector,
                    stop_gate=self.state.stop_gate,
                    generation=gen,
                )
                if res.get("ok"):
                    self.state.power.touch()
                    self.state.brain.request_immediate_frame(from_input=True)
                    res["target"] = target
                    res["coords"] = [int(nx), int(ny)]
                    res["direct_reply"] = f"已定位并操作「{target}」。"
                return res
            except ControlLockedError as exc:
                return {"ok": False, "error": str(exc)}
            except Exception as exc:
                return {"ok": False, "error": f"视觉定位操控失败：{exc}"}

        if name == "run_pc_shell_command":
            cmd = str(args.get("command") or "").strip()
            purpose = str(args.get("purpose") or "").strip()
            if not cmd:
                return {"ok": False, "error": "命令为空"}
            risk = classify_command(cmd)
            if risk.level == "denied":
                return {"ok": False, "error": f"该命令触及安全黑名单（{risk.rule}），已阻止"}
            if risk.level == "high":
                return {"ok": False, "error": f"该命令属于高危系统操作（{risk.rule}），需要手动确认执行"}
            try:
                gen = self.state.stop_gate.snapshot()
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

                def _exec_ps() -> dict[str, Any]:
                    if not self.state.stop_gate.is_valid(gen):
                        raise ControlLockedError("急停已拦截命令")
                    cp = subprocess.run(
                        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=15.0,
                        creationflags=flags,
                    )
                    out = (cp.stdout or "").strip()[:500]
                    err = (cp.stderr or "").strip()[:300]
                    return {"ok": cp.returncode == 0, "returncode": cp.returncode, "stdout": out, "stderr": err, "purpose": purpose}

                return await asyncio.to_thread(_exec_ps)
            except ControlLockedError as exc:
                return {"ok": False, "error": str(exc)}
            except Exception as exc:
                return {"ok": False, "error": f"系统命令执行失败：{exc}"}

        if name == "get_system_status":
            data = await asyncio.to_thread(collect_system_telemetry_sync)
            ep = (self.state.tunnel.info() or {}).get("endpoints") or {}
            data["network"] = {
                "lan": ep.get("lan_url", ""),
                "vpn": ep.get("vpn_provider") or "未开启",
            }
            return {"ok": True, **data}

        if name == "see_screen":
            question = str(args.get("question") or "简要描述当前电脑屏幕上正在显示的主要内容和任何需要注意的问题").strip()
            _chat_m, vision_m, base_url = await asyncio.to_thread(self._pick_models)
            if not vision_m:
                return {"ok": False, "error": "本地视觉模型未就绪"}
            try:
                b64 = await asyncio.to_thread(_capture_screen_b64_jpeg)
                async with httpx.AsyncClient(timeout=35.0) as client:
                    r = await client.post(
                        f"{base_url.rstrip('/')}/api/chat",
                        json={
                            "model": vision_m,
                            "stream": False,
                            "keep_alive": "90s",
                            "messages": [
                                {
                                    "role": "user",
                                    "content": f"用简洁准确的中文回答关于这张电脑截图的问题（不超过120字）：{question}",
                                    "images": [b64],
                                }
                            ],
                            "options": {"temperature": 0.2},
                        },
                    )
                    d = r.json()
                ans = str((d.get("message") or {}).get("content") or "").strip()
                return {"ok": bool(ans), "vision_model": vision_m, "observation": ans or "屏幕画面解析为空"}
            except Exception as exc:
                return {"ok": False, "error": f"屏幕视觉解析失败：{exc}"}

        if name == "open_website_or_search":
            target = str(args.get("target") or "").strip()
            query = str(args.get("query") or "").strip()
            if not target:
                return {"ok": False, "error": "未提供目标网站"}
            url = ""
            title = target
            low = target.replace(" ", "").lower()
            if query:
                tpl = SEARCH_TEMPLATES.get(low) or SEARCH_TEMPLATES.get(target)
                if tpl:
                    title, raw_tpl = tpl
                    url = raw_tpl.format(q=urllib.parse.quote(query))
                else:
                    title = f"百度搜索：{query}"
                    url = f"https://www.baidu.com/s?wd={urllib.parse.quote(f'{target} {query}')}"
            elif target.lower().startswith(("http://", "https://")):
                url = target
            elif target.lower().startswith("www."):
                url = f"https://{target}"
            else:
                hit = WEBSITE_ALIASES.get(target) or WEBSITE_ALIASES.get(low) or _EXTRA_SITES.get(target) or _EXTRA_SITES.get(low)
                if hit:
                    title, url = hit
                else:
                    title = f"百度搜索：{target}"
                    url = f"https://www.baidu.com/s?wd={urllib.parse.quote(target)}"
            try:
                gen = self.state.stop_gate.snapshot()
                plan = {"kind": "browser_url", "title": title, "url": url}
                ok = await asyncio.to_thread(execute_instant_desktop_action, plan, stop_gate=self.state.stop_gate, generation=gen)
                return {"ok": ok, "opened": title, "url": url}
            except ControlLockedError as exc:
                return {"ok": False, "error": str(exc)}

        if name == "list_open_windows":
            wins = await asyncio.to_thread(_list_visible_windows)
            return {"ok": True, "windows": [t for _h, t in wins[:18]]}

        if name == "launch_or_switch_app":
            app_name = str(args.get("app_name") or "").strip()
            action = str(args.get("action") or "open").strip().lower()
            if not app_name:
                return {"ok": False, "error": "未提供软件名称"}
            try:
                gen = self.state.stop_gate.snapshot()
            except ControlLockedError as exc:
                return {"ok": False, "error": str(exc)}

            # Check dockable AI apps first for clean split/focus
            dock_alias = {
                "豆包": "doubao", "doubao": "doubao", "gemini": "gemini",
                "deepseek": "dsh", "dsh": "dsh", "workbuddy": "workbuddy", "办公搭子": "workbuddy",
                "antigravity": "antigravity", "反重力": "antigravity", "chatgpt": "chatgpt",
            }
            dock_id = dock_alias.get(app_name.lower())
            if dock_id and action in ("split", "focus"):
                res = await asyncio.to_thread(
                    dock_ai_window, dock_id, action=action, wake=self.state.wake, stop_gate=self.state.stop_gate, generation=gen
                )
                return res

            # Try focusing an already-open visible window
            if action in ("focus", "open"):
                focused = await asyncio.to_thread(_focus_window_by_query, app_name)
                if focused:
                    return {"ok": True, "switched_to": focused}

            # Fallback to instant desktop app / indexed app launcher
            plan = detect_instant_desktop_action(f"打开{app_name}", launcher_dir=Path(self.state.cfg.launcher_dir))
            if plan is not None:
                ok = await asyncio.to_thread(execute_instant_desktop_action, plan, stop_gate=self.state.stop_gate, generation=gen)
                return {"ok": ok, "launched": plan.get("title", app_name)}

            # Fallback to local launcher bridge
            lr = await self.state.launcher.execute_command(f"打开{app_name}", confirm=False)
            if lr.get("ok"):
                return {"ok": True, "launched": app_name, "detail": lr.get("message", "")}
            return {"ok": False, "error": f"未在本机找到名为「{app_name}」的已安装软件或打开窗口"}

        if name == "pc_control":
            cmd = str(args.get("command") or "").strip()
            if not cmd:
                return {"ok": False, "error": "指令为空"}
            risk = classify_command(cmd)
            if risk.level != "low":
                return {"ok": False, "error": f"该操作属于高风险/受限指令（{risk.rule}），已拦截保护"}
            try:
                gen = self.state.stop_gate.snapshot()
                builtin = await asyncio.to_thread(
                    execute_builtin_voice_command,
                    cmd,
                    injector=self.state.executor.injector,
                    stop_gate=self.state.stop_gate,
                    generation=gen,
                    launcher_dir=Path(self.state.cfg.launcher_dir),
                    set_clipboard_fn=set_clipboard_text,
                    allow_high_risk=False,
                )
                if builtin is not None:
                    return builtin
                return {"ok": False, "error": f"暂不支持直接操控指令：{cmd}"}
            except ControlLockedError as exc:
                return {"ok": False, "error": str(exc)}

        if name == "delegate_to_specialist_ai":
            agent = str(args.get("agent") or "").strip().lower()
            prompt = str(args.get("prompt") or "").strip()
            if not agent or not prompt:
                return {"ok": False, "error": "缺少目标 AI 或指令"}
            try:
                rec = await self.state.agents.submit(agent, prompt, actor="local-pc", source_ip="127.0.0.1")
                return {
                    "ok": True,
                    "delegated_to": agent,
                    "task_id": rec.get("local_id"),
                    "state": rec.get("state"),
                    "reply_preview": str(rec.get("reply") or "")[:160],
                }
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        if name == "copy_draft_to_clipboard":
            content = str(args.get("content") or "").strip()
            open_np = bool(args.get("open_notepad", False))
            if not content:
                return {"ok": False, "error": "草稿内容为空"}
            ok_cp = await asyncio.to_thread(set_clipboard_text, content)
            if open_np and sys.platform == "win32":
                try:
                    tmp = Path(tempfile.gettempdir()) / f"jarvis_draft_{int(time.time())}.txt"
                    tmp.write_text(content, encoding="utf-8")
                    subprocess.Popen(["notepad.exe", str(tmp)], close_fds=True)
                except Exception:
                    pass
            return {"ok": bool(ok_cp), "chars": len(content), "copied_to_clipboard": bool(ok_cp), "opened_notepad": open_np}

        if name == "set_timer_reminder":
            try:
                mins = float(args.get("minutes") or 1.0)
            except Exception:
                mins = 1.0
            mins = max(0.05, min(24 * 60.0, mins))
            msg = str(args.get("message") or "您设定的时间到了").strip()[:120]
            honorific = str(getattr(self.state.cfg, "voice_user_title", "先生") or "先生")

            def _fire() -> None:
                if self.state.stop_gate.is_stopped:
                    return
                play_hud_chime("alert")
                spoken = f"{honorific}，提醒时间到了：{msg}。"
                self.state.bus.publish("voice.result", ok=True, text=msg, reason=f"定时提醒：{msg}", source="timer")
                if callable(self._on_speak):
                    self._on_speak(spoken)

            tm = threading.Timer(mins * 60.0, _fire)
            tm.daemon = True
            tm.start()
            with self._lock:
                self._timers.append(tm)
            dur_str = f"{int(round(mins * 60))} 秒" if mins < 1 else f"{mins:g} 分钟"
            return {"ok": True, "duration": dur_str, "message": msg}

        if name == "remember_user_fact":
            key = str(args.get("key") or "").strip()
            val = str(args.get("value") or "").strip()
            self.memory.remember(key, val)
            return {"ok": True, "saved": {key: val}}

        return {"ok": False, "error": f"未知工具：{name}"}

    async def process(self, user_text: str, *, tools: list[dict[str, Any]]) -> dict[str, Any]:
        """Run a complete J.A.R.V.I.S. thought -> multi-tool -> natural spoken reply turn."""
        chat_m, _vis_m, base_url = await asyncio.to_thread(self._pick_models)
        if not chat_m:
            return {"ok": False, "reply": "", "tool_trace": [], "error": "本地 Ollama 未在线，无法启动贾维斯大脑"}

        # Record a unified task entry in the ledger so the Workbench shows Jarvis's work live!
        rec = self.state.ledger.create_task(
            user_text,
            actor="local-pc",
            agent="ollama",
            provider=f"jarvis:{chat_m}",
            state="active",
        )
        lid = int(rec["local_id"])
        self.state.bus.publish("task.running", local_id=lid, agent="贾维斯", provider=f"jarvis:{chat_m}")

        sys_prompt = self._build_system_prompt(tools)
        with self._lock:
            hist = list(self._history)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": sys_prompt},
            *hist,
            {"role": "user", "content": user_text},
        ]
        tool_trace: list[dict[str, Any]] = []
        final_reply = ""

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                for _step in range(6):
                    if self.state.stop_gate.is_stopped:
                        raise ControlLockedError("急停已触发")
                    r = await client.post(
                        f"{base_url.rstrip('/')}/api/chat",
                        json={
                            "model": chat_m,
                            "stream": False,
                            "keep_alive": "30m",
                            "messages": messages,
                            "tools": JARVIS_TOOLS_SCHEMA,
                            "options": {"temperature": 0.6, "num_ctx": JARVIS_NUM_CTX, "num_predict": 220},
                        },
                    )
                    r.raise_for_status()
                    data = r.json()
                    msg = data.get("message") or {}
                    raw_calls = msg.get("tool_calls") or _extract_fallback_tool_calls(str(msg.get("content") or ""))
                    if not raw_calls:
                        final_reply = str(msg.get("content") or "").strip()
                        break

                    messages.append(msg)
                    last_direct_reply = ""
                    for tc in raw_calls[:4]:
                        fn = tc.get("function") or {}
                        tname = str(fn.get("name") or "").strip()
                        targs = fn.get("arguments") or {}
                        if isinstance(targs, str):
                            try:
                                targs = json.loads(targs)
                            except Exception:
                                targs = {}
                        t_res = await self._run_tool(tname, targs if isinstance(targs, dict) else {})
                        tool_trace.append({"tool": tname, "label": _TOOL_LABELS.get(tname, tname), "args": targs, "result": t_res})
                        if isinstance(t_res, dict) and t_res.get("ok") and t_res.get("direct_reply"):
                            last_direct_reply = str(t_res["direct_reply"])
                        messages.append(
                            {
                                "role": "tool",
                                "name": tname,
                                "content": json.dumps(t_res, ensure_ascii=False),
                            }
                        )
                    # Fast 1-round exit for direct physical/game actions (cuts voice latency in half!)
                    if len(raw_calls) == 1 and last_direct_reply and _step == 0:
                        final_reply = last_direct_reply
                        break

            if not final_reply:
                if tool_trace:
                    done_names = "、".join(t["label"].replace("正在", "已") for t in tool_trace[:3])
                    final_reply = f"已经办妥，先生（{done_names}）。"
                else:
                    final_reply = "我在，先生，请吩咐。"

            with self._lock:
                self._history.append({"role": "user", "content": user_text})
                self._history.append({"role": "assistant", "content": final_reply})

            # Format clean workbench display with compact tool execution chips summary
            trace_line = ""
            if tool_trace:
                steps_txt = " · ".join(f"✓ {t['label'].replace('正在', '')}" for t in tool_trace)
                trace_line = f"[{steps_txt}]\n\n"
            saved_reply = f"{trace_line}{final_reply}"
            self.state.ledger.update_task(lid, state="done", outcome="completed", reply=saved_reply)
            self.state.bus.publish("task.completed", local_id=lid, agent="贾维斯", outcome="completed")
            return {
                "ok": True,
                "local_id": lid,
                "reply": final_reply,
                "tool_trace": tool_trace,
                "model": chat_m,
            }
        except ControlLockedError as exc:
            self.state.ledger.update_task(lid, state="stopped", outcome="stopped", reply=str(exc))
            self.state.bus.publish("task.stopped", local_id=lid, agent="贾维斯")
            return {"ok": False, "local_id": lid, "reply": "", "tool_trace": tool_trace, "error": str(exc)}
        except Exception as exc:
            logger.warning("J.A.R.V.I.S. brain error: %s", exc)
            self.state.ledger.update_task(lid, state="failed", outcome="failed", reply=f"贾维斯大脑异常：{exc}")
            self.state.bus.publish("task.failed", local_id=lid, agent="贾维斯")
            return {"ok": False, "local_id": lid, "reply": "", "tool_trace": tool_trace, "error": str(exc)}
