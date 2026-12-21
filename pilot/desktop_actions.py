"""Fast-path real-Windows-desktop actions & real-desktop prompt wrapper for AI brains.

Ensures:
  1. Simple single-intent "打开网页版抖音 / 打开B站 / 打开微信 / 百度搜xxx" executes in ~0.1s
     directly in the user's REAL Windows default browser / desktop (zero LLM wait!).
  2. Complex multi-step tasks sent to Antigravity/GPT include an explicit real-Windows-desktop
     directive so Antigravity NEVER opens links inside its internal sandbox browser subagent.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

# Explicit real-desktop directive for Antigravity so it NEVER delegates to its built-in sandbox webview
ANTIGRAVITY_REAL_DESKTOP_PREFIX = (
    "【来自用户手机「掌舵」的真实电脑桌面指令】\n"
    "严格要求：\n"
    "1. 必须在用户真实的 Windows 电脑桌面上执行！打开任何网页或网站，必须使用 PowerShell "
    "`Start-Process \"https://...\"` 在用户本机默认浏览器（Edge/Chrome）中打开，"
    "严禁使用内置网页浏览器（browser subagent）！\n"
    "2. 打开本地软件优先使用 `Start-Process` 或 `cua-driver` MCP；需要点击/输入桌面界面优先用已安装的 `cua-driver`。\n"
    "3. 执行尽量简洁快速，完成后用 1–2 句简短中文汇报结果即可。\n\n"
    "用户指令："
)

WEBSITE_ALIASES: dict[str, tuple[str, str]] = {
    "抖音": ("抖音网页版", "https://www.douyin.com"),
    "网页版抖音": ("抖音网页版", "https://www.douyin.com"),
    "抖音网页版": ("抖音网页版", "https://www.douyin.com"),
    "douyin": ("抖音网页版", "https://www.douyin.com"),
    "b站": ("哔哩哔哩", "https://www.bilibili.com"),
    "B站": ("哔哩哔哩", "https://www.bilibili.com"),
    "哔哩哔哩": ("哔哩哔哩", "https://www.bilibili.com"),
    "bilibili": ("哔哩哔哩", "https://www.bilibili.com"),
    "知乎": ("知乎", "https://www.zhihu.com"),
    "小红书": ("小红书", "https://www.xiaohongshu.com"),
    "微博": ("微博", "https://weibo.com"),
    "百度": ("百度", "https://www.baidu.com"),
    "淘宝": ("淘宝", "https://www.taobao.com"),
    "京东": ("京东", "https://www.jd.com"),
    "拼多多": ("拼多多", "https://www.pinduoduo.com"),
    "github": ("GitHub", "https://github.com"),
    "youtube": ("YouTube", "https://www.youtube.com"),
    "油管": ("YouTube", "https://www.youtube.com"),
    "谷歌": ("Google", "https://www.google.com"),
    "google": ("Google", "https://www.google.com"),
    "腾讯视频": ("腾讯视频", "https://v.qq.com"),
    "爱奇艺": ("爱奇艺", "https://www.iqiyi.com"),
    "优酷": ("优酷", "https://www.youku.com"),
    "网易云网页": ("网易云音乐网页版", "https://music.163.com"),
    "qq音乐网页": ("QQ音乐网页版", "https://y.qq.com"),
    "翻译": ("百度翻译", "https://fanyi.baidu.com"),
    "高德地图": ("高德地图", "https://ditu.amap.com"),
    "百度地图": ("百度地图", "https://map.baidu.com"),
    "豆包网页": ("豆包网页版", "https://www.doubao.com"),
    "豆包网页版": ("豆包网页版", "https://www.doubao.com"),
    "网页版豆包": ("豆包网页版", "https://www.doubao.com"),
    "deepseek网页": ("DeepSeek 网页版", "https://chat.deepseek.com"),
    "chatgpt网页": ("ChatGPT 网页版", "https://chatgpt.com"),
}

BUILTIN_DESKTOP_APPS: dict[str, tuple[str, list[str]]] = {
    "记事本": ("记事本", ["notepad.exe"]),
    "notepad": ("记事本", ["notepad.exe"]),
    "计算器": ("计算器", ["calc.exe"]),
    "画图": ("画图", ["mspaint.exe"]),
    "任务管理器": ("任务管理器", ["taskmgr.exe"]),
    "文件资源管理器": ("文件资源管理器", ["explorer.exe"]),
    "我的电脑": ("文件资源管理器", ["explorer.exe"]),
    "资源管理器": ("文件资源管理器", ["explorer.exe"]),
    "浏览器": ("Edge 浏览器", ["msedge.exe"]),
    "edge": ("Edge 浏览器", ["msedge.exe"]),
    "chrome": ("Chrome 浏览器", ["chrome.exe"]),
    "谷歌浏览器": ("Chrome 浏览器", ["chrome.exe"]),
    "设置": ("Windows 设置", ["explorer.exe", "ms-settings:"]),
    "系统设置": ("Windows 设置", ["explorer.exe", "ms-settings:"]),
}

# Multi-step / reasoning markers that MUST go to the AI instead of fast-path
_COMPLEX_RE = re.compile(
    r"(并且|然后|接着|顺便|帮我写|帮我查|帮我分析|帮我总结|帮我改|帮我做|写一段|代码|报错|解释|对比|评论|点赞|关注|下载|发送给|回复)"
)

_OPEN_PREFIX_RE = re.compile(r"^(?:请|帮我|给我)?(?:打开|开启|启动|进入|去|访问)\s*(.+?)(?:吧|一下)?[。！!？?]*$")
_SEARCH_SITE_RE = re.compile(
    r"^(?:请|帮我)?(?:在|用)?(百度|抖音|b站|B站|哔哩哔哩|知乎|小红书|淘宝|京东|github|GitHub|谷歌|Google)(?:里|上)?(?:搜一下|搜索|搜|查一下)\s*(.+?)[。！!？?]*$"
)
_URL_RE = re.compile(r"^(https?://\S+|www\.\S+\.\S+)$", re.I)

SEARCH_TEMPLATES: dict[str, tuple[str, str]] = {
    "百度": ("百度搜索", "https://www.baidu.com/s?wd={q}"),
    "抖音": ("抖音搜索", "https://www.douyin.com/search/{q}"),
    "b站": ("B站搜索", "https://search.bilibili.com/all?keyword={q}"),
    "哔哩哔哩": ("B站搜索", "https://search.bilibili.com/all?keyword={q}"),
    "知乎": ("知乎搜索", "https://www.zhihu.com/search?type=content&q={q}"),
    "小红书": ("小红书搜索", "https://www.xiaohongshu.com/search_result?keyword={q}"),
    "淘宝": ("淘宝搜索", "https://s.taobao.com/search?q={q}"),
    "京东": ("京东搜索", "https://search.jd.com/Search?keyword={q}"),
    "github": ("GitHub 搜索", "https://github.com/search?q={q}"),
    "谷歌": ("Google 搜索", "https://www.google.com/search?q={q}"),
    "google": ("Google 搜索", "https://www.google.com/search?q={q}"),
}


def wrap_antigravity_prompt(text: str) -> str:
    return ANTIGRAVITY_REAL_DESKTOP_PREFIX + text.strip()


def _open_url_in_real_browser(url: str) -> None:
    if sys.platform == "win32":
        os.startfile(url)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", url], close_fds=True)


def _find_indexed_app(target_name: str, launcher_dir: Path | None) -> tuple[str, str, str] | None:
    if launcher_dir is None:
        return None
    idx_path = launcher_dir / "indexed_apps.json"
    if not idx_path.exists():
        return None
    try:
        raw = json.loads(idx_path.read_text(encoding="utf-8-sig"))
        apps = raw if isinstance(raw, list) else raw.get("apps", [])
    except Exception:
        return None
    low = target_name.lower()
    for entry in apps:
        name = str(entry.get("name") or "").strip()
        aliases = [str(a).strip().lower() for a in (entry.get("aliases") or [])]
        if name.lower() == low or low in aliases:
            lt = str(entry.get("launch_type") or entry.get("kind") or "exe")
            tgt = str(entry.get("target") or "")
            if tgt:
                return name, lt, tgt
    return None


def detect_instant_desktop_action(
    text: str,
    *,
    launcher_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Pure intent detection with ZERO OS side effects. Returns an action plan or None."""
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 48:
        return None
    if _COMPLEX_RE.search(cleaned):
        return None

    ms = _SEARCH_SITE_RE.match(cleaned)
    if ms:
        site_key = ms.group(1).lower()
        query = ms.group(2).strip()
        tpl = SEARCH_TEMPLATES.get(site_key) or SEARCH_TEMPLATES.get(ms.group(1))
        if tpl and query:
            label, url_tpl = tpl
            url = url_tpl.format(q=urllib.parse.quote(query))
            return {
                "kind": "browser_search",
                "title": label,
                "url": url,
                "reply": f"已请求电脑默认浏览器打开「{label}：{query}」，请查看电脑确认",
            }

    mo = _OPEN_PREFIX_RE.match(cleaned)
    if not mo:
        return None
    target = mo.group(1).strip()
    if not target:
        return None

    if _URL_RE.match(target):
        url = target if target.lower().startswith(("http://", "https://")) else f"https://{target}"
        return {
            "kind": "browser_url",
            "title": url,
            "url": url,
            "reply": f"已请求电脑默认浏览器打开 {url}，请查看电脑确认",
        }

    t_norm = target.replace(" ", "").lower()
    site_hit = WEBSITE_ALIASES.get(target) or WEBSITE_ALIASES.get(t_norm)
    if site_hit:
        title, url = site_hit
        return {
            "kind": "browser_url",
            "title": title,
            "url": url,
            "reply": f"已请求电脑默认浏览器打开「{title}」（{url}），请查看电脑确认",
        }

    app_hit = BUILTIN_DESKTOP_APPS.get(target) or BUILTIN_DESKTOP_APPS.get(t_norm)
    if app_hit:
        title, cmd = app_hit
        return {
            "kind": "desktop_app",
            "title": title,
            "cmd": list(cmd),
            "reply": f"已请求电脑打开「{title}」，请查看电脑确认",
        }

    idx_hit = _find_indexed_app(target, launcher_dir)
    if idx_hit is not None:
        app_name, lt, tgt = idx_hit
        return {
            "kind": "indexed_app",
            "title": app_name,
            "launch_type": lt,
            "target": tgt,
            "reply": f"已请求电脑打开软件「{app_name}」，请查看电脑确认",
        }
    return None


def _launch_windows_app(cmd: list[str], *, fallback_url: str | None = None) -> None:
    """Launch a Windows executable cleanly using ShellExecuteW (`os.startfile`) to resolve App Paths."""
    if not cmd:
        return
    if sys.platform != "win32":
        subprocess.Popen(cmd, close_fds=True)
        return
    if len(cmd) == 1:
        try:
            os.startfile(cmd[0])  # type: ignore[attr-defined]
            return
        except OSError:
            pass
    try:
        subprocess.Popen(cmd, close_fds=True)
        return
    except OSError:
        if fallback_url:
            _open_url_in_real_browser(fallback_url)
            return
        raise


def execute_instant_desktop_action(
    plan: dict[str, Any],
    *,
    stop_gate: Any = None,
    generation: int | None = None,
) -> bool:
    """Execute a detected desktop action plan inside the short StopGate fence. Returns True if committed."""
    kind = plan.get("kind")

    def _run() -> None:
        if kind in ("browser_url", "browser_search"):
            _open_url_in_real_browser(str(plan["url"]))
        elif kind == "desktop_app":
            cmd = list(plan["cmd"])
            fallback = "https://www.baidu.com" if any(
                b in (cmd[0].lower() if cmd else "") for b in ("msedge", "chrome", "firefox")
            ) else None
            _launch_windows_app(cmd, fallback_url=fallback)
        elif kind == "indexed_app":
            if sys.platform == "win32":
                lt = str(plan.get("launch_type") or "exe")
                tgt = str(plan.get("target") or "")
                if lt == "startapp":
                    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{tgt}"], close_fds=True)
                elif lt == "exe" and Path(tgt).exists():
                    subprocess.Popen([tgt], close_fds=True)
                else:
                    os.startfile(tgt)  # type: ignore[attr-defined]

    if stop_gate is not None and generation is not None:
        ok, _ = stop_gate.run_if_valid(generation, _run)
        return ok
    _run()
    return True


def try_instant_desktop_action(
    text: str,
    *,
    launcher_dir: Path | None = None,
    execute: bool = True,
    stop_gate: Any = None,
    generation: int | None = None,
) -> dict[str, Any] | None:
    """Detect and optionally execute a single-intent real-desktop open/search command."""
    plan = detect_instant_desktop_action(text, launcher_dir=launcher_dir)
    if plan is None:
        return None
    if execute:
        committed = execute_instant_desktop_action(plan, stop_gate=stop_gate, generation=generation)
        if not committed:
            return {**plan, "aborted": True}
    return plan


_TYPE_CMD_RE = re.compile(r"^(?:请|帮我)?(?:输入|打字|写入|粘贴)\s*[:：]?\s*(.+)$")


def execute_builtin_voice_command(
    text: str,
    *,
    injector: Any,
    stop_gate: Any,
    generation: int,
    launcher_dir: Path | None = None,
    set_clipboard_fn: Any = None,
    allow_high_risk: bool = False,
) -> dict[str, Any] | None:
    """Native Windows fallback for voice computer control (works without external voice-ai-launcher).

    Every mutating Win32 action is strictly fenced by `stop_gate.run_if_valid(generation, ...)`.
    Returns a result dict if handled, or None if unrecognized.
    """
    raw = text.strip().rstrip("。！!？?")
    if not raw:
        return None
    low = raw.lower().replace(" ", "")

    def _fenced(fn: Any, *args: Any) -> bool:
        ok, _ = stop_gate.run_if_valid(generation, fn, *args)
        return bool(ok)

    # 1) Volume & Media keys (native Win32 VK_VOLUME_* / VK_MEDIA_*)
    if any(k in low for k in ("音量加", "音量+", "调大音量", "声音大", "放大声音", "增大音量")):
        steps = 4 if any(k in low for k in ("很多", "最大", "大点")) else 2
        for _ in range(steps):
            if not _fenced(injector.press_combo, ["volume_up"]):
                return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已调大电脑音量"}

    if any(k in low for k in ("音量减", "音量-", "调小音量", "声音小", "降低音量", "减小音量")):
        steps = 4 if any(k in low for k in ("很多", "最小", "小点")) else 2
        for _ in range(steps):
            if not _fenced(injector.press_combo, ["volume_down"]):
                return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已调小电脑音量"}

    if any(k in low for k in ("静音", "取消静音", "闭麦")):
        if not _fenced(injector.press_combo, ["volume_mute"]):
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已切换静音"}

    if low in ("播放暂停", "暂停", "播放", "继续播放", "暂停播放"):
        if not _fenced(injector.press_combo, ["media_play_pause"]):
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已切换播放/暂停"}

    if low in ("下一首", "切歌", "下一曲", "下一个视频"):
        if not _fenced(injector.press_combo, ["media_next"]):
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已切换下一首"}

    if low in ("上一首", "上一曲"):
        if not _fenced(injector.press_combo, ["media_prev"]):
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已切换上一首"}

    # 2) Navigation, scrolling, mouse clicks & common shortcuts
    if any(k in low for k in ("向下滚", "往下滚", "向下滑", "往下滑", "下一页", "下翻")):
        if not _fenced(injector.scroll_here, 0, -6):
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已向下滚动页面"}

    if any(k in low for k in ("向上滚", "往上滚", "向上滑", "往上滑", "上一页", "上翻")):
        if not _fenced(injector.scroll_here, 0, 6):
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已向上滚动页面"}

    if low in ("点击", "左键", "左键点击", "点一下"):
        if not _fenced(injector.click_here, "left", 1):
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已在当前光标位置左键点击"}

    if low in ("双击", "左键双击"):
        if not _fenced(injector.click_here, "left", 2):
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已在当前光标位置双击"}

    if low in ("右键", "右键点击"):
        if not _fenced(injector.click_here, "right", 1):
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": "已在当前光标位置右键点击"}

    shortcut_map: list[tuple[tuple[str, ...], list[str], str]] = [
        (("回车", "按回车", "确认", "发送"), ["return"], "已按下回车"),
        (("退格", "删除", "删掉"), ["backspace"], "已按下退格"),
        (("退出", "取消", "esc"), ["escape"], "已按下 Esc"),
        (("切窗口", "切换窗口", "下一个窗口"), ["alt", "tab"], "已切换窗口"),
        (("返回桌面", "回到桌面", "显示桌面", "最小化全部"), ["win", "d"], "已切换显示桌面"),
        (("复制",), ["ctrl", "c"], "已执行复制 (Ctrl+C)"),
        (("粘贴",), ["ctrl", "v"], "已执行粘贴 (Ctrl+V)"),
        (("撤销", "撤回"), ["ctrl", "z"], "已执行撤销 (Ctrl+Z)"),
        (("全选",), ["ctrl", "a"], "已执行全选 (Ctrl+A)"),
        (("刷新", "刷新页面"), ["f5"], "已刷新页面 (F5)"),
        (("截屏", "截图", "电脑截屏"), ["win", "shift", "s"], "已呼出系统截图工具"),
    ]
    for aliases, combo, msg in shortcut_map:
        if low in aliases:
            if not _fenced(injector.press_combo, combo):
                return {"ok": False, "message": "已被急停拦截"}
            return {"ok": True, "message": msg}

    # 3) Dictate text directly into current PC cursor: "输入 xxx" / "打字 xxx"
    tm = _TYPE_CMD_RE.match(raw)
    if tm:
        content = tm.group(1).strip()
        if content:
            if set_clipboard_fn is not None and set_clipboard_fn(content):
                import time as _t

                _t.sleep(0.05)
                if not _fenced(injector.press_combo, ["ctrl", "v"]):
                    return {"ok": False, "message": "已被急停拦截"}
            else:
                for ch in content[:300]:
                    if not _fenced(injector.type_unicode_char, ch):
                        return {"ok": False, "message": "已被急停拦截"}
            return {"ok": True, "message": f"已输入到电脑光标处：{content[:40]}"}

    # 4) High-risk commands (ONLY when caller already verified 409 confirm + PIN!)
    if allow_high_risk:
        if any(k in low for k in ("锁屏", "锁定电脑", "锁住电脑")):
            import ctypes as _ct

            if sys.platform == "win32":
                if not _fenced(_ct.windll.user32.LockWorkStation):
                    return {"ok": False, "message": "已被急停拦截"}
            return {"ok": True, "message": "已锁定电脑屏幕"}

    # 5) Instant open website / desktop app ("打开抖音", "打开记事本", "在B站搜Rust")
    plan = detect_instant_desktop_action(raw, launcher_dir=launcher_dir)
    if plan is not None:
        try:
            committed = execute_instant_desktop_action(plan, stop_gate=stop_gate, generation=generation)
        except OSError as exc:
            return {"ok": False, "message": f"启动「{plan.get('title') or raw}」失败：{exc}"}
        if not committed:
            return {"ok": False, "message": "已被急停拦截"}
        return {"ok": True, "message": str(plan.get("reply") or f"已打开 {plan.get('title')}")}

    return None
