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


def _launch_indexed_app(target_name: str, launcher_dir: Path | None) -> tuple[bool, str]:
    if launcher_dir is None:
        return False, ""
    idx_path = launcher_dir / "indexed_apps.json"
    if not idx_path.exists():
        return False, ""
    try:
        raw = json.loads(idx_path.read_text(encoding="utf-8-sig"))
        apps = raw if isinstance(raw, list) else raw.get("apps", [])
    except Exception:
        return False, ""
    low = target_name.lower()
    for entry in apps:
        name = str(entry.get("name") or "").strip()
        aliases = [str(a).strip().lower() for a in (entry.get("aliases") or [])]
        if name.lower() == low or low in aliases:
            lt = str(entry.get("launch_type") or entry.get("kind") or "exe")
            tgt = str(entry.get("target") or "")
            if not tgt:
                continue
            if sys.platform == "win32":
                if lt == "startapp":
                    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{tgt}"], close_fds=True)
                elif lt == "exe" and Path(tgt).exists():
                    subprocess.Popen([tgt], close_fds=True)
                else:
                    os.startfile(tgt)  # type: ignore[attr-defined]
            return True, name
    return False, ""


def try_instant_desktop_action(
    text: str,
    *,
    launcher_dir: Path | None = None,
    execute: bool = True,
) -> dict[str, Any] | None:
    """Detect unambiguous single-intent real-desktop open/search commands and run them in <0.1s.

    Returns None when the prompt should be handled by the selected AI brain.
    """
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 48:
        return None
    if _COMPLEX_RE.search(cleaned):
        return None

    # 1) Direct site search: "在抖音搜美食" / "百度搜天气"
    ms = _SEARCH_SITE_RE.match(cleaned)
    if ms:
        site_key = ms.group(1).lower()
        query = ms.group(2).strip()
        tpl = SEARCH_TEMPLATES.get(site_key) or SEARCH_TEMPLATES.get(ms.group(1))
        if tpl and query:
            label, url_tpl = tpl
            url = url_tpl.format(q=urllib.parse.quote(query))
            if execute:
                _open_url_in_real_browser(url)
            return {
                "kind": "browser_search",
                "title": label,
                "url": url,
                "reply": f"已直接在你电脑默认浏览器打开「{label}：{query}」",
            }

    # 2) Direct open command: "打开网页版抖音" / "打开B站" / "打开 https://..." / "打开微信"
    mo = _OPEN_PREFIX_RE.match(cleaned)
    if not mo:
        return None
    target = mo.group(1).strip()
    if not target:
        return None

    # 2a) Explicit URL
    if _URL_RE.match(target):
        url = target if target.lower().startswith(("http://", "https://")) else f"https://{target}"
        if execute:
            _open_url_in_real_browser(url)
        return {
            "kind": "browser_url",
            "title": url,
            "url": url,
            "reply": f"已直接在你电脑默认浏览器打开 {url}",
        }

    # 2b) Well-known website aliases ("网页版抖音", "抖音", "B站", "知乎", ...)
    t_norm = target.replace(" ", "").lower()
    # Also strip leading "电脑"/"桌面"/"浏览器" noise
    for noise in ("电脑上的", "电脑里的", "电脑版", "电脑", "网页", "网站"):
        if t_norm != noise and t_norm in WEBSITE_ALIASES:
            break
    site_hit = WEBSITE_ALIASES.get(target) or WEBSITE_ALIASES.get(t_norm)
    if site_hit:
        title, url = site_hit
        if execute:
            _open_url_in_real_browser(url)
        return {
            "kind": "browser_url",
            "title": title,
            "url": url,
            "reply": f"已直接在你电脑默认浏览器打开「{title}」（{url}）",
        }

    # 2c) Built-in Windows desktop apps
    app_hit = BUILTIN_DESKTOP_APPS.get(target) or BUILTIN_DESKTOP_APPS.get(t_norm)
    if app_hit:
        title, cmd = app_hit
        if execute and sys.platform == "win32":
            subprocess.Popen(cmd, close_fds=True)
        return {
            "kind": "desktop_app",
            "title": title,
            "reply": f"已直接在你电脑打开「{title}」",
        }

    # 2d) Exact match in user's 162 indexed PC apps (e.g. 微信, QQ, 网易云音乐, etc.)
    if execute:
        ok, app_name = _launch_indexed_app(target, launcher_dir)
        if ok:
            return {
                "kind": "desktop_app",
                "title": app_name,
                "reply": f"已直接在你电脑打开软件「{app_name}」",
            }
    return None
