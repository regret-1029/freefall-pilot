"""Sub-10ms PC & DirectInput Game Action Reflex Engine + Multi-Step Macro Executor.

Solves two core demands simultaneously:
1. Ultra-low-latency voice reflexes (<10ms after ASR, ZERO 7B LLM wait) for real-time keyboard,
   mouse, and 3D/2D game controls ("跳一下", "往前走两秒", "冲刺", "按E", "视角往右转", "连点5下左键").
2. Universal multi-step macro execution (`execute_input_macro`) used by both the fast reflex layer
   and J.A.R.V.I.S. tool-calling brain so voice control can perform ANY operation on Windows —
   including DirectInput scan-code keys, timed key holds, raw relative 3D camera pans, drags,
   unicode typing, and StopGate-fenced immediate release on emergency stop.
"""

from __future__ import annotations

import re
import time
from typing import Any

from .stop_gate import ControlLockedError
from .wake import set_clipboard_text
from .win32_injector import VK_MAP, WinInputInjector
from .win32_screen import get_primary_display_geometry

_CN_NUMS: dict[str, float] = {
    "零": 0, "半": 0.5, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

_KEY_ALIASES: dict[str, str] = {
    "空格": "space", "空格键": "space", "跳": "space", "跳跃": "space",
    "回车": "return", "回车键": "return", "确认": "return", "换行": "return", "enter": "return",
    "退格": "backspace", "删除": "backspace", "删": "backspace",
    "esc": "escape", "退出": "escape", "返回键": "escape", "取消键": "escape",
    "tab": "tab", "切换键": "tab",
    "shift": "shift", "左shift": "lshift", "右shift": "rshift", "加速": "shift", "冲刺键": "shift",
    "ctrl": "ctrl", "control": "ctrl", "左ctrl": "lctrl", "右ctrl": "rctrl", "蹲": "ctrl",
    "alt": "alt", "左alt": "lalt", "右alt": "ralt",
    "win": "win", "开始键": "win", "窗口键": "win",
    "上": "up", "上键": "up", "方向上": "up", "上方向": "up",
    "下": "down", "下键": "down", "方向下": "down", "下方向": "down",
    "左": "left", "左键头": "left", "方向左": "left", "左方向": "left",
    "右": "right", "右键头": "right", "方向右": "right", "右方向": "right",
    "大写": "capslock", "波浪": "grave", "波浪键": "grave",
    "减号": "minus", "加号": "equal", "等号": "equal",
    "f1": "f1", "f2": "f2", "f3": "f3", "f4": "f4", "f5": "f5", "f6": "f6",
    "f7": "f7", "f8": "f8", "f9": "f9", "f10": "f10", "f11": "f11", "f12": "f12",
}


def parse_cn_number(token: str, default: float = 1.0) -> float:
    s = (token or "").strip()
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        pass
    if s in _CN_NUMS:
        return _CN_NUMS[s]
    if s.startswith("十") and len(s) == 2 and s[1] in _CN_NUMS:
        return 10.0 + _CN_NUMS[s[1]]
    if s.endswith("半") and len(s) == 2 and s[0] in _CN_NUMS:
        return _CN_NUMS[s[0]] + 0.5
    return default


def normalize_key_name(raw: str) -> str | None:
    """Normalize Chinese/English key label to a valid `VK_MAP` key name."""
    s = (raw or "").strip().lower()
    if not s:
        return None
    s = re.sub(r"^(?:按键|键盘|按)", "", s).strip()
    if s.endswith("键") and len(s) > 1 and s[:-1] in _KEY_ALIASES:
        s = s[:-1]
    elif s.endswith("键") and len(s) == 2 and s[0] in VK_MAP:
        s = s[0]
    if s in _KEY_ALIASES:
        return _KEY_ALIASES[s]
    if s in VK_MAP:
        return s
    return None


def _norm_to_screen_xy(nx: float, ny: float) -> tuple[float, float]:
    """Convert normalized screen coordinates (0..1000 or 0..1) to physical desktop pixels."""
    left, top, sw, sh = get_primary_display_geometry()
    fx = float(nx)
    fy = float(ny)
    if fx <= 1.0 and fy <= 1.0 and (fx > 0.0 or fy > 0.0):
        px = left + max(0.0, min(1.0, fx)) * max(1, sw - 1)
        py = top + max(0.0, min(1.0, fy)) * max(1, sh - 1)
    else:
        px = left + max(0.0, min(1000.0, fx)) / 1000.0 * max(1, sw - 1)
        py = top + max(0.0, min(1000.0, fy)) / 1000.0 * max(1, sh - 1)
    return px, py


def execute_input_macro(
    steps: list[dict[str, Any]],
    *,
    injector: WinInputInjector,
    stop_gate: Any,
    generation: int,
) -> dict[str, Any]:
    """Execute an ordered sequence of real PC & DirectInput game input steps safely under StopGate."""
    if not steps:
        return {"ok": False, "executed": 0, "error": "动作序列为空"}
    done_log: list[str] = []
    try:
        for raw_step in steps[:25]:
            if not stop_gate.is_valid(generation):
                injector.release_all()
                raise ControlLockedError("急停已中断键鼠/游戏动作")
            if not isinstance(raw_step, dict):
                continue
            op = str(raw_step.get("op") or raw_step.get("action") or "").strip().lower()
            if not op:
                continue

            if op == "release_all":
                rel = injector.release_all()
                done_log.append(f"松开全部按键({len(rel)})")
            elif op == "wait":
                sec = max(0.02, min(10.0, float(raw_step.get("seconds") or raw_step.get("duration_s") or 0.2)))
                deadline = time.monotonic() + sec
                while time.monotonic() < deadline:
                    if not stop_gate.is_valid(generation):
                        injector.release_all()
                        raise ControlLockedError("急停已中断等待")
                    time.sleep(min(0.02, max(0.002, deadline - time.monotonic())))
                done_log.append(f"等待 {sec:g}s")
            elif op == "key_tap":
                k = normalize_key_name(str(raw_step.get("key") or ""))
                if not k:
                    return {"ok": False, "executed": len(done_log), "error": f"不支持的按键：{raw_step.get('key')}"}
                cnt = max(1, min(30, int(raw_step.get("count") or 1)))
                hold_ms = int(raw_step.get("hold_ms") or 65)
                interval_ms = int(raw_step.get("interval_ms") or 65)
                use_sc = bool(raw_step.get("game_scancode", True))
                injector.key_tap(
                    k,
                    count=cnt,
                    hold_ms=hold_ms,
                    interval_ms=interval_ms,
                    game_scancode=use_sc,
                    stop_gate=stop_gate,
                    generation=generation,
                )
                done_log.append(f"按 {k.upper()}" + (f" ×{cnt}" if cnt > 1 else ""))
            elif op == "key_hold":
                raw_keys = raw_step.get("keys")
                if isinstance(raw_keys, list) and raw_keys:
                    keys = [nk for nk in (normalize_key_name(str(x)) for x in raw_keys) if nk]
                else:
                    nk = normalize_key_name(str(raw_step.get("key") or ""))
                    keys = [nk] if nk else []
                if not keys:
                    return {"ok": False, "executed": len(done_log), "error": "缺少要按住的按键"}
                dur = max(0.05, min(15.0, float(raw_step.get("duration_s") or raw_step.get("seconds") or 1.0)))
                injector.combo_hold(
                    keys,
                    dur,
                    game_scancode=bool(raw_step.get("game_scancode", True)),
                    stop_gate=stop_gate,
                    generation=generation,
                )
                done_log.append(f"按住 {'+'.join(k.upper() for k in keys)} {dur:g}s")
            elif op == "key_combo":
                raw_keys = raw_step.get("keys") or []
                if isinstance(raw_keys, str):
                    raw_keys = re.split(r"[+\s,]+", raw_keys)
                keys = [nk for nk in (normalize_key_name(str(x)) for x in raw_keys) if nk]
                if not keys:
                    return {"ok": False, "executed": len(done_log), "error": "组合键无效"}
                dur_s = float(raw_step.get("duration_s") or 0.0)
                if dur_s >= 0.08:
                    injector.combo_hold(keys, dur_s, game_scancode=bool(raw_step.get("game_scancode", False)), stop_gate=stop_gate, generation=generation)
                else:
                    hold_ms = int(raw_step.get("hold_ms") or 45)
                    injector.press_combo(keys, hold_ms=hold_ms, game_scancode=bool(raw_step.get("game_scancode", False)))
                done_log.append(f"组合键 {'+'.join(k.upper() for k in keys)}")
            elif op == "key_down":
                k = normalize_key_name(str(raw_step.get("key") or ""))
                if not k:
                    return {"ok": False, "executed": len(done_log), "error": f"未知按键：{raw_step.get('key')}"}
                injector.key_down(k, game_scancode=bool(raw_step.get("game_scancode", True)))
                done_log.append(f"持续按住 {k.upper()}")
            elif op == "key_up":
                k = normalize_key_name(str(raw_step.get("key") or ""))
                if k:
                    injector.key_up(k, game_scancode=bool(raw_step.get("game_scancode", True)))
                    done_log.append(f"松开 {k.upper()}")
            elif op == "mouse_click":
                btn = str(raw_step.get("button") or "left").strip().lower()
                if btn not in ("left", "right", "middle"):
                    btn = "left"
                cnt = max(1, min(30, int(raw_step.get("count") or 1)))
                x_val = raw_step.get("x")
                y_val = raw_step.get("y")
                if x_val is not None and y_val is not None:
                    px, py = _norm_to_screen_xy(float(x_val), float(y_val))
                    injector.click(px, py, button=btn, count=cnt)
                else:
                    injector.click_here(button=btn, count=cnt)
                done_log.append(f"鼠标{btn}点击" + (f" ×{cnt}" if cnt > 1 else ""))
            elif op == "mouse_hold":
                btn = str(raw_step.get("button") or "left").strip().lower()
                dur = max(0.05, min(15.0, float(raw_step.get("duration_s") or raw_step.get("seconds") or 1.0)))
                x_val, y_val = raw_step.get("x"), raw_step.get("y")
                px, py = _norm_to_screen_xy(float(x_val), float(y_val)) if (x_val is not None and y_val is not None) else (None, None)
                injector.mouse_hold(btn, dur, x=px, y=py, stop_gate=stop_gate, generation=generation)
                done_log.append(f"按住鼠标{btn} {dur:g}s")
            elif op == "mouse_down":
                btn = str(raw_step.get("button") or "left").strip().lower()
                injector.mouse_down_here(btn if btn in ("left", "right", "middle") else "left")
                done_log.append(f"按住鼠标{btn}")
            elif op == "mouse_up":
                btn = str(raw_step.get("button") or "left").strip().lower()
                injector.mouse_up_here(btn if btn in ("left", "right", "middle") else "left")
                done_log.append(f"松开鼠标{btn}")
            elif op == "mouse_move":
                if raw_step.get("x") is None or raw_step.get("y") is None:
                    continue
                px, py = _norm_to_screen_xy(float(raw_step["x"]), float(raw_step["y"]))
                injector.move(px, py)
                done_log.append("移动光标")
            elif op == "mouse_move_raw":
                dx = int(raw_step.get("dx") or 0)
                dy = int(raw_step.get("dy") or 0)
                dur = float(raw_step.get("duration_s") or 0.16)
                injector.move_rel_raw(dx, dy, duration_s=dur, stop_gate=stop_gate, generation=generation)
                done_log.append(f"视角转动({dx},{dy})")
            elif op == "mouse_drag":
                px1, py1 = _norm_to_screen_xy(float(raw_step.get("x1") or 500), float(raw_step.get("y1") or 500))
                px2, py2 = _norm_to_screen_xy(float(raw_step.get("x2") or 500), float(raw_step.get("y2") or 500))
                btn = str(raw_step.get("button") or "left").strip().lower()
                dur = float(raw_step.get("duration_s") or 0.25)
                injector.mouse_drag(px1, py1, px2, py2, button=btn, duration_s=dur, stop_gate=stop_gate, generation=generation)
                done_log.append("鼠标拖拽")
            elif op == "mouse_scroll":
                dy = int(raw_step.get("dy") or 0)
                dx = int(raw_step.get("dx") or 0)
                injector.scroll_here(dx, dy)
                done_log.append(f"滚轮({dy})")
            elif op == "type_text":
                txt = str(raw_step.get("text") or "")
                press_enter = bool(raw_step.get("press_enter", False))
                if txt:
                    if any(ord(c) > 127 for c in txt) and set_clipboard_text(txt):
                        time.sleep(0.04)
                        injector.press_combo(["ctrl", "v"])
                    else:
                        for ch in txt[:300]:
                            if not stop_gate.is_valid(generation):
                                raise ControlLockedError("急停已中断输入")
                            injector.type_unicode_char(ch)
                    if press_enter:
                        time.sleep(0.04)
                        injector.key_tap("return", hold_ms=45, game_scancode=False)
                    done_log.append(f"输入文本({len(txt)}字)")
            else:
                return {"ok": False, "executed": len(done_log), "error": f"不支持的动作类型：{op}"}
    except ControlLockedError:
        injector.release_all()
        raise
    return {"ok": True, "executed": len(done_log), "actions": done_log, "summary": " → ".join(done_log)}


# =============================================================================
# Sub-10ms Deterministic Spoken PC & Game Reflex Parser (ZERO LLM latency!)
# =============================================================================

_DUR_PAT = r"(\d+(?:\.\d+)?|[半一二两三四五六七八九十]+)\s*秒(?:钟)?"
_CNT_PAT = r"(\d+|[一二两三四五六七八九十]+)\s*[次下遍]"

_STOP_ALL_RE = re.compile(
    r"^(?:快)?(?:停下|停止移动|别动|松开|松开按键|松开所有键|全部松开|松手)[。！!？?\s]*$"
)
_MOVE_HOLD_RE = re.compile(
    rf"^(?:帮我|请|快)?(?P<cont>一直|持续|按住)?\s*"
    rf"(?P<dir>往前走|向前走|前进|往前跑|向前跑|冲刺|加速跑|往后退|向后退|后退|往左走|向左走|左移|往右走|向右走|右移|蹲下|下蹲|趴下)"
    rf"(?:\s*{_DUR_PAT})?[。！!？?\s]*$"
)
_KEY_HOLD_RE = re.compile(
    rf"^(?:帮我|请)?(?:一直|持续)?按住\s*(?P<key>[A-Za-z0-9]+|空格|回车|Shift|Ctrl|Alt|左键|右键|鼠标左键|鼠标右键|上|下|左|右|Tab|Esc)"
    rf"(?:\s*{_DUR_PAT})?[。！!？?\s]*$",
    re.IGNORECASE,
)
_KEY_COMBO_RE = re.compile(
    r"^(?:帮我|请)?(?:按下?|敲一下?)?\s*"
    r"(?P<k1>Ctrl|Control|Alt|Shift|Win|Command)\s*(?:\+|加|\s)\s*(?P<k2>[A-Za-z0-9]|F(?:1[0-2]|[1-9])|Tab|Esc|Space|空格|Enter|回车|Delete|Del|Up|Down|Left|Right)"
    r"[。！!？?\s]*$",
    re.IGNORECASE,
)
_KEY_TAP_RE = re.compile(
    rf"^(?:帮我|请|快)?(?:(?P<rapid>连按|狂按|按)\s*(?:{_CNT_PAT})?\s*)?"
    rf"(?P<key>跳一下|跳跃|跳起来|跳|换弹|交互|开背包|打开背包|打开地图|空格键?|回车键?|Esc|Tab|Shift|Ctrl|Alt|F(?:1[0-2]|[1-9])|[A-Za-z0-9]键?)"
    rf"(?:\s*{_CNT_PAT})?[。！!？?\s]*$",
    re.IGNORECASE,
)
_MOUSE_CLICK_RE = re.compile(
    rf"^(?:帮我|请|快)?(?P<verb>双击|连点|狂点|点击|点一下|点|开火|射击|攻击|左键|右键|瞄准|开镜)"
    rf"(?:\s*{_CNT_PAT})?\s*(?P<btn>左键|右键|鼠标左键|鼠标右键|中键)?(?:\s*{_CNT_PAT})?[。！!？?\s]*$"
)
_CAMERA_TURN_RE = re.compile(
    r"^(?:帮我|请|快)?(?:视角|镜头|画面)?\s*"
    r"(?P<dir>往左转|向左转|左转|往左看|向左看|往右转|向右转|右转|往右看|向右看|转身|回头|向后转|往上看|向上看|抬头|往下看|向下看|低头)"
    r"(?P<amp>一点点?|稍微|少许|大幅|多一点|很多|大转)?[。！!？?\s]*$"
)
_SCROLL_RE = re.compile(
    r"^(?:帮我|请)?(?:页面|网页|屏幕|滚轮)?\s*(?P<dir>向上滚|往上滚|上滚|向上翻|滚轮放大|放大视角|向下滚|往下滚|下滚|向下翻|滚轮缩小|缩小视角)(?:动)?[。！!？?\s]*$"
)
_TYPE_RE = re.compile(r"^(?:帮我)?(?:打字|输入文字|键入)[：:\s]+(.+)$")


def parse_fast_reflex_action(text: str) -> dict[str, Any] | None:
    """Detect unambiguous real-time keyboard, mouse, or game actions for sub-10ms execution.

    Returns `{"steps": [...], "label": "...", "spoken_ack": "..."}` or `None` if the utterance
    needs full J.A.R.V.I.S. LLM reasoning / vision / conversation.
    """
    raw = str(text or "").strip()
    if not raw or len(raw) > 48:
        return None

    # 1. Instant release / stop moving
    if _STOP_ALL_RE.match(raw):
        return {
            "steps": [{"op": "release_all"}],
            "label": "松开全部按键",
            "spoken_ack": "",  # Silent / chime only so zero delay in gaming!
            "chime": "done",
        }

    # 2. Movement & sprint holds ("往前走2秒", "冲刺3秒", "一直往前走", "往左走")
    m = _MOVE_HOLD_RE.match(raw)
    if m:
        cont = bool(m.group("cont"))
        d = m.group("dir")
        dur_tok = m.group(3)
        dur = parse_cn_number(dur_tok, 0.9) if dur_tok else (0.0 if cont else 0.9)
        key_map: dict[str, list[str]] = {
            "往前走": ["w"], "向前走": ["w"], "前进": ["w"], "往前跑": ["w"], "向前跑": ["w"],
            "冲刺": ["shift", "w"], "加速跑": ["shift", "w"],
            "往后退": ["s"], "向后退": ["s"], "后退": ["s"],
            "往左走": ["a"], "向左走": ["a"], "左移": ["a"],
            "往右走": ["d"], "向右走": ["d"], "右移": ["d"],
            "蹲下": ["ctrl"], "下蹲": ["ctrl"], "趴下": ["z"],
        }
        keys = key_map[d]
        if cont and not dur_tok:
            steps = [{"op": "key_down", "key": k, "game_scancode": True} for k in keys]
            return {"steps": steps, "label": f"持续{d}", "spoken_ack": "", "chime": "done"}
        return {
            "steps": [{"op": "key_hold", "keys": keys, "duration_s": max(0.15, min(12.0, dur)), "game_scancode": True}],
            "label": f"{d} {dur:g}秒",
            "spoken_ack": "",
            "chime": "done",
        }

    # 3. Explicit key / mouse hold ("按住W 2秒", "按住左键3秒", "一直按住Shift")
    m = _KEY_HOLD_RE.match(raw)
    if m:
        k_raw = m.group("key").strip().lower()
        dur_tok = m.group(2)
        is_cont = raw.startswith(("一直", "持续")) and not dur_tok
        dur = parse_cn_number(dur_tok, 1.2) if dur_tok else 1.2
        if k_raw in ("左键", "鼠标左键", "右键", "鼠标右键"):
            btn = "right" if "右" in k_raw else "left"
            if is_cont:
                return {"steps": [{"op": "mouse_down", "button": btn}], "label": f"按住鼠标{btn}", "spoken_ack": "", "chime": "done"}
            return {"steps": [{"op": "mouse_hold", "button": btn, "duration_s": dur}], "label": f"按住{k_raw} {dur:g}秒", "spoken_ack": "", "chime": "done"}
        nk = normalize_key_name(k_raw)
        if nk:
            if is_cont:
                return {"steps": [{"op": "key_down", "key": nk, "game_scancode": True}], "label": f"按住 {nk.upper()}", "spoken_ack": "", "chime": "done"}
            return {"steps": [{"op": "key_hold", "key": nk, "duration_s": dur, "game_scancode": True}], "label": f"按住 {nk.upper()} {dur:g}秒", "spoken_ack": "", "chime": "done"}

    # 4. Explicit key combo ("按Ctrl+S", "按Alt+Tab")
    m = _KEY_COMBO_RE.match(raw)
    if m:
        k1 = normalize_key_name(m.group("k1"))
        k2 = normalize_key_name(m.group("k2"))
        if k1 and k2:
            # Never auto-run Alt+F4 silently if accidental? Keep explicit "按Alt+F4" working since user asked!
            return {
                "steps": [{"op": "key_combo", "keys": [k1, k2]}],
                "label": f"组合键 {k1.upper()}+{k2.upper()}",
                "spoken_ack": "",
                "chime": "done",
            }

    # 5. 3D Game camera turn ("视角往右转", "转身", "往上看")
    m = _CAMERA_TURN_RE.match(raw)
    if m:
        d = m.group("dir")
        amp = m.group("amp") or ""
        scale = 0.45 if amp in ("一点", "一点点", "稍微", "少许") else (1.75 if amp in ("大幅", "多一点", "很多", "大转") else 1.0)
        dx, dy = 0, 0
        if "左" in d:
            dx = int(-420 * scale)
        elif "右" in d:
            dx = int(420 * scale)
        elif d in ("转身", "回头", "向后转"):
            dx = int(920 * scale)
        elif "上" in d or d == "抬头":
            dy = int(-260 * scale)
        elif "下" in d or d == "低头":
            dy = int(260 * scale)
        return {
            "steps": [{"op": "mouse_move_raw", "dx": dx, "dy": dy, "duration_s": 0.16}],
            "label": f"视角{d}",
            "spoken_ack": "",
            "chime": "done",
        }

    # 6. Mouse clicks / attack / aim ("左键", "开火", "连点5下左键", "双击", "右键瞄准")
    m = _MOUSE_CLICK_RE.match(raw)
    if m:
        verb = m.group("verb")
        btn_tok = m.group("btn") or ""
        cnt_tok = m.group(2) or m.group(4) or ""
        # Avoid false trigger on bare single character "点"
        if verb == "点" and not btn_tok and not cnt_tok:
            return None
        btn = "right" if ("右" in verb or "右" in btn_tok or verb in ("瞄准", "开镜")) else ("middle" if "中" in btn_tok else "left")
        cnt = 2 if verb == "双击" else int(round(parse_cn_number(cnt_tok, 3.0 if verb in ("连点", "狂点") else 1.0)))
        return {
            "steps": [{"op": "mouse_click", "button": btn, "count": max(1, min(20, cnt))}],
            "label": f"{verb}" + (f" ×{cnt}" if cnt > 1 else ""),
            "spoken_ack": "",
            "chime": "done",
        }

    # 7. Scroll ("向下滚", "滚轮放大")
    m = _SCROLL_RE.match(raw)
    if m:
        d = m.group("dir")
        dy = 6 if any(w in d for w in ("上", "放大")) else -6
        return {
            "steps": [{"op": "mouse_scroll", "dy": dy}],
            "label": d,
            "spoken_ack": "",
            "chime": "done",
        }

    # 8. Game & PC key taps ("跳一下", "按E", "按F", "换弹", "连按3次空格", "按1")
    m = _KEY_TAP_RE.match(raw)
    if m:
        rapid = m.group("rapid") or ""
        k_tok = m.group("key").strip()
        cnt_tok = m.group(2) or m.group(4) or ""
        # Require explicit "按..." prefix for bare single English letters/digits so normal words aren't hijacked
        if len(k_tok) == 1 and not rapid:
            return None
        special_game_keys = {
            "跳一下": "space", "跳跃": "space", "跳起来": "space", "跳": "space",
            "换弹": "r", "交互": "e", "开背包": "tab", "打开背包": "tab", "打开地图": "m",
        }
        nk = special_game_keys.get(k_tok) or normalize_key_name(k_tok)
        if nk:
            cnt = int(round(parse_cn_number(cnt_tok, 3.0 if rapid in ("连按", "狂按") else 1.0)))
            return {
                "steps": [{"op": "key_tap", "key": nk, "count": max(1, min(20, cnt)), "hold_ms": 65, "game_scancode": True}],
                "label": f"按 {nk.upper()}" + (f" ×{cnt}" if cnt > 1 else ""),
                "spoken_ack": "",
                "chime": "done",
            }

    # 9. Explicit direct typing ("打字：你好世界")
    m = _TYPE_RE.match(raw)
    if m:
        content = m.group(1).strip()
        if content:
            return {
                "steps": [{"op": "type_text", "text": content, "press_enter": False}],
                "label": f"输入文字({len(content)}字)",
                "spoken_ack": "",
                "chime": "done",
            }

    return None
