"""Real-time Per-AI Desktop Client Monitor: Live Local Transcripts + Unobstructed Window Mirror.

Provides genuine, zero-fabrication visibility into what every AI client on the user's PC is
doing right now:
1. Live Window Status & Live Mirror (`PrintWindow` with `PW_RENDERFULLCONTENT=2`): captures
   real-time frames of open desktop AI windows (Antigravity, Doubao, Gemini, DeepSeek,
   WorkBuddy, ChatGPT, CC Switch) even while covered behind Freefall Pilot.
2. Live Local Transcript Tail Readers (strictly read-only under `Path.home()`, tailing only
   the last ~160 KB so multi-MB logs parse in <5ms):
   - Antigravity (`~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl`)
   - Codex CLI (`~/.codex/sessions/**/rollout-*.jsonl`)
   - Ollama / Freefall / J.A.R.V.I.S. (filtered live tasks from Pilot ledger + Ollama `/api/ps`)
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import datetime as _dt
import io
import json
import logging
from pathlib import Path
import re
import sys
import time
from typing import Any

from PIL import Image

from .wake import WakeManager
from .win32_screen import ensure_dpi_aware
from .window_dock import _find_visible_window

logger = logging.getLogger("pilot.client_monitor")

_PW_RENDERFULLCONTENT = 2

_WIN32_FUNCS: tuple[Any, Any] | None = None


def _get_win32_dlls() -> tuple[Any, Any]:
    """Return private user32/gdi32 WinDLL instances with explicit 64-bit handle signatures."""
    global _WIN32_FUNCS
    if _WIN32_FUNCS is not None:
        return _WIN32_FUNCS
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    u32.IsIconic.argtypes = [wintypes.HWND]
    u32.IsIconic.restype = wintypes.BOOL
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.GetWindowRect.restype = wintypes.BOOL
    u32.GetWindowDC.argtypes = [wintypes.HWND]
    u32.GetWindowDC.restype = wintypes.HDC
    u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u32.ReleaseDC.restype = ctypes.c_int
    u32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    u32.PrintWindow.restype = wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL

    _WIN32_FUNCS = (u32, gdi32)
    return _WIN32_FUNCS

_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>")

_FRIENDLY_TOOL_NAMES: dict[str, str] = {
    "read_file": "读取文件",
    "edit_file": "编辑代码",
    "write_file": "写入文件",
    "run_command": "执行终端命令",
    "search_web": "联网检索",
    "invoke_subagent": "调度子代理",
    "update_steps": "更新进度清单",
    "update_focus": "切换阶段",
}

# Matching rules aligned with WakeManager + window_dock.py
CLIENT_WINDOW_SPECS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # app_id -> (title_keywords, process_names)
    "antigravity": (("antigravity",), ("antigravity.exe",)),
    "doubao": (("豆包", "doubao"), ("doubao.exe",)),
    "gemini": (("gemini",), ("gemini.exe",)),
    "dsh": (("deepseek",), ("deepseek.exe",)),
    "deepseek": (("deepseek",), ("deepseek.exe",)),
    "workbuddy": (("workbuddy", "办公搭子"), ("workbuddy.exe",)),
    "chatgpt": (("chatgpt",), ("chatgpt.exe",)),
    "ccswitch": (("cc switch", "ccswitch", "云端代理"), ("cc-switch.exe", "ccswitch.exe")),
}


def _tail_utf8_lines(path: Path, max_bytes: int = 180_000) -> list[str]:
    """Read the last `max_bytes` of a UTF-8 JSONL file cleanly in <5ms."""
    size = path.stat().st_size
    with path.open("rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
            f.readline()  # discard partial first line
        raw = f.read()
    return raw.decode("utf-8", errors="replace").splitlines()


def _iso_from_mtime(mtime: float) -> str:
    return _dt.datetime.fromtimestamp(mtime, tz=_dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def find_ai_client_window(app_id: str, wake: WakeManager | None = None) -> dict[str, Any]:
    """Locate the real visible Windows desktop window for a given AI client."""
    aid = str(app_id or "").strip().lower()
    if sys.platform != "win32" or not aid:
        return {"open": False, "minimized": False, "hwnd": 0, "title": "", "can_mirror": False}

    title_kws, proc_names = CLIENT_WINDOW_SPECS.get(aid, ((), ()))
    if wake is not None:
        specs_map = getattr(wake, "specs", None)
        spec = specs_map.get(aid) if isinstance(specs_map, dict) else None
        if spec is not None:
            t_set = set(title_kws)
            p_set = set(proc_names)
            for kw in getattr(spec, "title_keywords", ()) or ():
                t_set.add(str(kw).lower())
            for pn in getattr(spec, "process_names", ()) or ():
                p_set.add(str(pn).lower())
            title_kws = tuple(t_set)
            proc_names = tuple(p_set)

    if not title_kws and not proc_names:
        return {"open": False, "minimized": False, "hwnd": 0, "title": "", "can_mirror": False}

    hwnd, title = _find_visible_window(
        title_keywords=title_kws,
        process_names=proc_names,
        exclude_title_substrings=("Freefall Pilot Dynamic Island", "掌舵 · Freefall Pilot", "-siw"),
    )
    if not hwnd:
        return {"open": False, "minimized": False, "hwnd": 0, "title": "", "can_mirror": False}

    u32, _ = _get_win32_dlls()
    minimized = bool(u32.IsIconic(hwnd))
    rect = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(rect))
    w = max(0, int(rect.right - rect.left))
    h = max(0, int(rect.bottom - rect.top))
    if not minimized and (w < 120 or h < 120):
        return {"open": False, "minimized": False, "hwnd": 0, "title": "", "can_mirror": False}
    can_mirror = (not minimized) and w >= 120 and h >= 120
    return {
        "open": True,
        "minimized": minimized,
        "hwnd": int(hwnd),
        "title": title,
        "width": w,
        "height": h,
        "can_mirror": can_mirror,
    }


def capture_client_window_jpeg(
    app_id: str,
    *,
    wake: WakeManager | None = None,
    max_width: int = 1120,
    quality: int = 76,
) -> tuple[bytes | None, str]:
    """Capture an unobstructed live JPEG snapshot of a desktop AI client via `PrintWindow`."""
    if sys.platform != "win32":
        return None, "仅支持 Windows 桌面端实时窗口画面"
    win = find_ai_client_window(app_id, wake=wake)
    if not win["open"]:
        return None, "该 AI 桌面窗口尚未打开"
    if win["minimized"] or not win["can_mirror"]:
        return None, "窗口已最小化，点击「切到前台」展开即可查看实时画面"

    hwnd = int(win["hwnd"])
    ensure_dpi_aware()
    u32, gdi32 = _get_win32_dlls()
    rect = wintypes.RECT()
    if not u32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None, "无法读取窗口尺寸"
    w = int(rect.right - rect.left)
    h = int(rect.bottom - rect.top)
    if w < 100 or h < 100 or w > 7680 or h > 4320:
        return None, "窗口尺寸异常，暂无法抓图"

    hdc = u32.GetWindowDC(hwnd)
    if not hdc:
        return None, "无法获取窗口设备上下文"
    memdc = gdi32.CreateCompatibleDC(hdc)
    if not memdc:
        u32.ReleaseDC(hwnd, hdc)
        return None, "无法创建兼容设备上下文"
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    if not bmp:
        gdi32.DeleteDC(memdc)
        u32.ReleaseDC(hwnd, hdc)
        return None, "无法创建窗口位图缓存"
    old = gdi32.SelectObject(memdc, bmp)
    try:
        ok = u32.PrintWindow(hwnd, memdc, _PW_RENDERFULLCONTENT)
        if not ok:
            ok = u32.PrintWindow(hwnd, memdc, 0)
        if not ok:
            return None, "窗口拒绝后台抓图，请点击「左右分屏」直接并排查看"

        class _BIH(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        bmi = _BIH(biSize=ctypes.sizeof(_BIH), biWidth=w, biHeight=-h, biPlanes=1, biBitCount=32)
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(memdc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        im = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
    finally:
        if old:
            gdi32.SelectObject(memdc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(memdc)
        u32.ReleaseDC(hwnd, hdc)

    if im.width > max_width:
        nh = max(1, int(round(im.height * (max_width / float(im.width)))))
        im = im.resize((max_width, nh), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=max(40, min(92, int(quality))))
    return out.getvalue(), ""


def read_antigravity_live(
    *,
    brain_root: Path | None = None,
    limit: int = 16,
) -> dict[str, Any]:
    """Read live user/assistant turns from the most recently active Antigravity conversation."""
    root = brain_root or (Path.home() / ".gemini" / "antigravity" / "brain")
    if not root.exists():
        return {"found": False, "state": "idle", "label": "未检测到本地会话", "messages": [], "session_id": "", "updated_ts": ""}

    candidates = list(root.glob("*/.system_generated/logs/transcript.jsonl"))
    if not candidates:
        return {"found": False, "state": "idle", "label": "暂无对话记录", "messages": [], "session_id": "", "updated_ts": ""}

    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    st = latest.stat()
    age_s = max(0.0, time.time() - st.st_mtime)
    session_id = latest.parent.parent.parent.name
    updated_ts = _iso_from_mtime(st.st_mtime)

    lines = _tail_utf8_lines(latest)
    messages: list[dict[str, Any]] = []
    last_status = ""
    last_type = ""
    last_has_tools = False
    for ln in lines:
        try:
            obj = json.loads(ln)
        except Exception:
            continue
        tp = str(obj.get("type") or "")
        status = str(obj.get("status") or "")
        ts = str(obj.get("created_at") or "")
        last_type = tp
        last_status = status

        if tp == "USER_INPUT":
            raw_c = str(obj.get("content") or "")
            if raw_c.lstrip().startswith("<CONTEXT_SUMMARY>"):
                messages.append({"role": "status", "text": "长对话上下文已自动压缩续接", "ts": ts, "meta": "Antigravity", "status": "done", "source": "client"})
                continue
            m = _USER_REQ_RE.search(raw_c)
            txt = (m.group(1) if m else raw_c).strip()
            if txt:
                messages.append({"role": "user", "text": txt[:1200], "ts": ts, "meta": "Antigravity 客户端", "status": "done", "source": "client"})
        elif tp == "PLANNER_RESPONSE":
            txt = str(obj.get("content") or "").strip()
            tcs = obj.get("tool_calls") or []
            last_has_tools = bool(tcs)
            model = str(obj.get("model") or "")
            err = str(obj.get("error") or "")
            if err:
                messages.append({"role": "status", "text": f"请求异常：{err[:160]}", "ts": ts, "meta": model, "status": "error", "source": "client"})
            elif txt:
                messages.append({"role": "assistant", "text": txt[:1600], "ts": ts, "meta": model or "Antigravity", "status": "done", "source": "client"})
            elif tcs:
                names = [
                    _FRIENDLY_TOOL_NAMES.get(str(tc.get("name") or ""), str(tc.get("name") or ""))
                    for tc in tcs
                    if isinstance(tc, dict) and tc.get("name")
                ]
                # Deduplicate while preserving order
                uniq_names = list(dict.fromkeys(names))
                focus = ""
                for tc in tcs:
                    if isinstance(tc, dict) and tc.get("name") == "update_focus":
                        focus = str((tc.get("args") or {}).get("focus") or "").strip('"')
                summary = focus or f"正在操作：{' · '.join(uniq_names[:4])}"
                if summary:
                    messages.append({"role": "status", "text": summary[:200], "ts": ts, "meta": model, "status": "active" if age_s < 15 else "done", "source": "client"})

    # Collapse consecutive non-error status rows so tool bursts never drown out real chat turns
    collapsed: list[dict[str, Any]] = []
    status_run = 0
    for msg in messages:
        if msg["role"] == "status" and msg.get("status") != "error":
            if collapsed and collapsed[-1]["role"] == "status" and collapsed[-1].get("status") != "error":
                status_run += 1
                collapsed[-1] = {**msg, "text": f"{msg['text']}（连续 {status_run} 步工具操作）"}
            else:
                status_run = 1
                collapsed.append(msg)
        else:
            status_run = 0
            collapsed.append(msg)

    trimmed = collapsed[-max(1, limit):]
    if last_status == "ERROR" and age_s < 120:
        live_state, live_label = "error", "最近一步超时/异常"
    elif age_s < 15.0 and (last_has_tools or last_type in ("USER_INPUT", "GENERIC")):
        live_state, live_label = "busy", "正在思考/执行工具"
    elif age_s < 300.0:
        live_state, live_label = "active", "最近活跃"
    else:
        live_state, live_label = "idle", "待命"

    preview = ""
    for m in reversed(trimmed):
        if m["role"] in ("assistant", "user", "status") and m["text"]:
            preview = m["text"].replace("\n", " ")[:64]
            break

    return {
        "found": True,
        "state": live_state,
        "label": live_label,
        "session_id": session_id[:8],
        "updated_ts": updated_ts,
        "preview": preview,
        "messages": trimmed,
    }


def _extract_codex_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                t = str(item.get("text") or "").strip()
                if t:
                    parts.append(t)
        return "\n".join(parts).strip()
    return ""


def read_codex_live(
    *,
    sessions_root: Path | None = None,
    limit: int = 16,
) -> dict[str, Any]:
    """Read live user/assistant messages from the most recently active Codex CLI session JSONL."""
    root = sessions_root or (Path.home() / ".codex" / "sessions")
    if not root.exists():
        return {"found": False, "state": "idle", "label": "暂无本地会话", "messages": [], "session_id": "", "updated_ts": ""}

    candidates = list(root.rglob("rollout-*.jsonl"))
    if not candidates:
        return {"found": False, "state": "idle", "label": "暂无本地会话", "messages": [], "session_id": "", "updated_ts": ""}

    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    st = latest.stat()
    age_s = max(0.0, time.time() - st.st_mtime)
    updated_ts = _iso_from_mtime(st.st_mtime)

    lines = _tail_utf8_lines(latest)
    messages: list[dict[str, Any]] = []
    in_task = False
    for ln in lines:
        try:
            obj = json.loads(ln)
        except Exception:
            continue
        tp = str(obj.get("type") or "")
        ts = str(obj.get("timestamp") or "")
        pl = obj.get("payload")
        if not isinstance(pl, dict):
            continue
        pt = str(pl.get("type") or "")
        if tp == "event_msg":
            if pt == "task_started":
                in_task = True
            elif pt == "task_complete":
                in_task = False
        elif tp == "response_item" and pt == "message":
            role = str(pl.get("role") or "")
            if role not in ("user", "assistant"):
                continue
            txt = _extract_codex_text(pl.get("content"))
            if not txt:
                continue
            # Filter out injected system/environment/AGENTS instruction wrappers
            if role == "user" and (
                txt.startswith("# AGENTS.md")
                or txt.startswith("<environment_context>")
                or txt.startswith("<permissions instructions>")
                or txt.startswith("<collaboration_mode>")
            ):
                continue
            messages.append(
                {
                    "role": role,
                    "text": txt[:1600],
                    "ts": ts,
                    "meta": "Codex 本地会话",
                    "status": "done",
                    "source": "client",
                }
            )

    trimmed = messages[-max(1, limit):]
    if in_task and age_s < 45.0:
        live_state, live_label = "busy", "正在执行任务"
    elif age_s < 300.0:
        live_state, live_label = "active", "会话活跃"
    else:
        live_state, live_label = "idle", "就绪"

    preview = ""
    for m in reversed(trimmed):
        if m["text"]:
            preview = m["text"].replace("\n", " ")[:64]
            break

    return {
        "found": True,
        "state": live_state,
        "label": live_label,
        "session_id": latest.stem[-8:],
        "updated_ts": updated_ts,
        "preview": preview,
        "messages": trimmed,
    }


def _pilot_tasks_as_messages(tasks: list[dict[str, Any]], agent_id: str, limit: int = 16) -> list[dict[str, Any]]:
    aid = str(agent_id or "").lower()
    matched = [t for t in tasks if str(t.get("agent") or "").lower() == aid]
    # Show oldest -> newest inside client chat feed
    matched = list(reversed(matched[:limit]))
    out: list[dict[str, Any]] = []
    for t in matched:
        ts = str(t.get("created_ts") or "")
        prov = str(t.get("provider") or "")
        lbl = "贾维斯" if prov.startswith("jarvis:") else (prov or aid)
        out.append(
            {
                "role": "user",
                "text": str(t.get("text") or ""),
                "ts": ts,
                "meta": f"掌舵 #{t.get('local_id')}",
                "status": "done",
                "source": "pilot",
                "local_id": t.get("local_id"),
            }
        )
        rep = str(t.get("reply") or "").strip()
        st = str(t.get("state") or "")
        out.append(
            {
                "role": "assistant",
                "text": rep or ("正在生成回复…" if st == "active" else ("已投递到桌面窗口" if t.get("outcome") in ("relayed", "launch_requested") else "暂无文本回复")),
                "ts": str(t.get("updated_ts") or ts),
                "meta": f"{lbl} · #{t.get('local_id')}",
                "status": st,
                "source": "pilot",
                "local_id": t.get("local_id"),
                "worktree_path": t.get("worktree_path") or "",
            }
        )
    return out


def build_all_clients_live_summary(
    *,
    tools: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    wake: WakeManager | None = None,
    brain_snap: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build real-time per-AI status & latest-message preview for all Crew Dock entries."""
    agy_live = read_antigravity_live(limit=4)
    codex_live = read_codex_live(limit=4)

    result: dict[str, dict[str, Any]] = {}
    all_ids = [str(t["id"]) for t in tools if t.get("id")]
    for extra in ("chatgpt", "ccswitch"):
        if extra not in all_ids:
            all_ids.append(extra)

    for aid in all_ids:
        low = aid.lower()
        win = find_ai_client_window(low, wake=wake)
        pilot_for_ai = [t for t in tasks if str(t.get("agent") or "").lower() == low]
        latest_pilot = pilot_for_ai[0] if pilot_for_ai else None
        pilot_busy = bool(latest_pilot and latest_pilot.get("state") in ("active", "queued"))

        live_state = "idle"
        live_badge = ""
        preview = ""
        updated_ts = ""
        has_live_messages = low in ("antigravity", "codex", "ollama", "freefall")

        if low == "antigravity":
            live_state = agy_live["state"] if agy_live["found"] else ("window_open" if win["open"] else "idle")
            live_badge = agy_live["label"] if agy_live["found"] else ("窗口已开" if win["open"] else "未打开")
            preview = agy_live.get("preview") or (win["title"] if win["open"] else "")
            updated_ts = agy_live.get("updated_ts") or ""
        elif low == "codex":
            if pilot_busy:
                live_state, live_badge = "busy", "执行中"
            elif codex_live["found"]:
                live_state, live_badge = codex_live["state"], codex_live["label"]
                preview = codex_live.get("preview") or ""
                updated_ts = codex_live.get("updated_ts") or ""
            else:
                live_state, live_badge = "idle", "直连就绪"
        elif low == "ollama":
            live_state = "busy" if pilot_busy else "active"
            live_badge = "生成中" if pilot_busy else "本地直连"
            if latest_pilot:
                preview = (str(latest_pilot.get("reply") or latest_pilot.get("text") or "")).replace("\n", " ")[:60]
                updated_ts = str(latest_pilot.get("updated_ts") or latest_pilot.get("created_ts") or "")
        elif low == "freefall":
            b = brain_snap or {}
            live_state = "busy" if pilot_busy else ("active" if b.get("connected") else "closed")
            live_badge = str(b.get("label") or ("已连接" if b.get("connected") else "未连接"))
            if latest_pilot:
                preview = str(latest_pilot.get("text") or "").replace("\n", " ")[:60]
                updated_ts = str(latest_pilot.get("updated_ts") or "")
        else:
            if win["open"]:
                live_state = "window_open"
                live_badge = "窗口已最小化" if win["minimized"] else "窗口运行中"
                preview = win["title"][:56]
            else:
                live_state = "closed"
                live_badge = "未打开"
                if latest_pilot:
                    preview = str(latest_pilot.get("text") or "").replace("\n", " ")[:56]
                    updated_ts = str(latest_pilot.get("created_ts") or "")

        result[aid] = {
            "id": aid,
            "live_state": live_state,
            "live_badge": live_badge,
            "preview": preview,
            "updated_ts": updated_ts,
            "window_open": bool(win["open"]),
            "window_minimized": bool(win["minimized"]),
            "window_title": str(win["title"] or ""),
            "can_mirror": bool(win["can_mirror"]),
            "has_live_messages": has_live_messages,
        }
    return result


def build_client_live_detail(
    agent_id: str,
    *,
    tasks: list[dict[str, Any]],
    wake: WakeManager | None = None,
    brain_snap: dict[str, Any] | None = None,
    limit: int = 16,
) -> dict[str, Any]:
    """Return full real-time client messages + live window metadata for a single AI tool."""
    aid = str(agent_id or "").strip().lower()
    win = find_ai_client_window(aid, wake=wake)
    is_gui = aid in CLIENT_WINDOW_SPECS
    pilot_msgs = _pilot_tasks_as_messages(tasks, aid, limit=limit)

    if aid == "antigravity":
        agy = read_antigravity_live(limit=limit)
        return {
            "ok": True,
            "agent_id": aid,
            "is_gui_client": True,
            "has_transcript": bool(agy["found"]),
            "source_label": f"Antigravity 实时会话 ({agy['session_id']})" if agy["found"] else "Antigravity 客户端",
            "live_state": agy["state"],
            "live_badge": agy["label"],
            "updated_ts": agy["updated_ts"],
            "window": win,
            "messages": agy["messages"] if agy["messages"] else pilot_msgs,
            "pilot_count": len(pilot_msgs) // 2,
        }

    if aid == "codex":
        cdx = read_codex_live(limit=limit)
        # Show Codex CLI live session turns alongside Pilot Codex runs
        msgs = cdx["messages"] if cdx["messages"] else pilot_msgs
        return {
            "ok": True,
            "agent_id": aid,
            "is_gui_client": False,
            "has_transcript": bool(cdx["found"]),
            "source_label": f"Codex 本地实时会话 ({cdx['session_id']})" if cdx["found"] else "Codex 直连记录",
            "live_state": cdx["state"],
            "live_badge": cdx["label"],
            "updated_ts": cdx["updated_ts"],
            "window": win,
            "messages": msgs,
            "pilot_count": len(pilot_msgs) // 2,
        }

    if aid == "ollama":
        return {
            "ok": True,
            "agent_id": aid,
            "is_gui_client": False,
            "has_transcript": True,
            "source_label": "Ollama & 贾维斯实时对话流",
            "live_state": "active",
            "live_badge": "本地直连",
            "updated_ts": pilot_msgs[-1]["ts"] if pilot_msgs else "",
            "window": win,
            "messages": pilot_msgs,
            "pilot_count": len(pilot_msgs) // 2,
        }

    if aid == "freefall":
        b = brain_snap or {}
        return {
            "ok": True,
            "agent_id": aid,
            "is_gui_client": False,
            "has_transcript": True,
            "source_label": f"Freefall 视觉控屏 · {b.get('provider') or '本地'} ({b.get('mode') or 'dry-run'})",
            "live_state": "active" if b.get("connected") else "closed",
            "live_badge": str(b.get("label") or "就绪"),
            "updated_ts": pilot_msgs[-1]["ts"] if pilot_msgs else "",
            "window": win,
            "messages": pilot_msgs,
            "pilot_count": len(pilot_msgs) // 2,
        }

    # Desktop GUI AI apps (豆包 / Gemini / DeepSeek / WorkBuddy / ChatGPT / CC Switch)
    return {
        "ok": True,
        "agent_id": aid,
        "is_gui_client": is_gui or bool(win["open"]),
        "has_transcript": False,
        "source_label": f"桌面窗口实况 · {win['title'][:36]}" if win["open"] else "桌面客户端未启动（点击下方一键打开并分屏）",
        "live_state": "window_open" if win["open"] else "closed",
        "live_badge": ("已最小化" if win["minimized"] else "实时画面中") if win["open"] else "未打开",
        "updated_ts": pilot_msgs[-1]["ts"] if pilot_msgs else "",
        "window": win,
        "messages": pilot_msgs,
        "pilot_count": len(pilot_msgs) // 2,
    }
