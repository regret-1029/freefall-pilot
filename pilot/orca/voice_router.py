"""Deterministic, conservative voice intent parser for agent switching, one-shot delegation, and model requests.

Design invariants:
- Pure deterministic rules — zero LLM guessing, zero silent misrouting.
- Strict sentence-start anchors ONLY: quoted text or meta-editing instructions such as
  "把文中的‘切到豆包’改成‘打开豆包’" ALWAYS stay `kind="normal"`.
- Ambiguous alias matches return `kind="ambiguous"` with candidate list instead of guessing.
"""

from __future__ import annotations

import re
from typing import Any

# Meta-editing / quoted-phrase guard: never intercept instructions discussing or replacing text.
_META_EDIT_PREFIX_RE = re.compile(
    r"^(?:把|将|请把|帮我把).*(?:改成|改为|换成|替换为|替换成|删掉|去掉|加到|写入)",
    re.IGNORECASE,
)
_QUOTE_CHARS = ('"', "'", "“", "”", "‘", "’", "「", "」", "『", "』", "`")

_STOP_TAKEOVER_RE = re.compile(
    r"^(?:请|帮我)?(?:暂停|急停|停一下|停止执行|别动了|我自己来(?:操作)?)"
    r"(?:[，,。！!？?\s]*(?:我自己来(?:操作)?|我来操作|我自己操作))?[。！!？?\s]*$"
)

_PC_CMD_RE = re.compile(r"^(?:控电脑|电脑操作|系统命令)[，,:：\s]+(.+)$")

_SWITCH_AGENT_RE = re.compile(
    r"^(?:请|帮我|给我)?(?:切换?到|换成|改用|用回|切回)\s*([^\s，,。！!？?：:]{1,28})[。！!？?\s]*$"
)

_ONESHOT_PREFIX_RE = re.compile(
    r"^(?:请|帮我)?(?:让|叫|请|用)\s*(.+)$"
)

_MODEL_EXPLICIT_RE = re.compile(
    r"^(?:请|帮我)?用\s*模型\s*([A-Za-z0-9][A-Za-z0-9._:/-]{1,48})\s*(?:帮我|替我|给我|来|去)?[，,:：\s]*(.+)$",
    re.IGNORECASE,
)
_MODEL_IMPLICIT_RE = re.compile(
    r"^(?:请|帮我)?用\s*([A-Za-z][A-Za-z0-9._:/-]{2,48})\s*(?:帮我|替我|给我|来|去)?[，,:：\s]*(.+)$",
    re.IGNORECASE,
)

# Role voice shortcuts (e.g. "切到编程助手" / "让文案助手写一段...")
_ROLE_ALIAS_MAP: dict[str, str] = {
    "编程": "coding",
    "写代码": "coding",
    "代码": "coding",
    "编程开发": "coding",
    "编程助手": "coding",
    "开发": "coding",
    "方案分析": "analysis",
    "分析": "analysis",
    "审查": "analysis",
    "方案": "analysis",
    "文案": "writing",
    "写作": "writing",
    "文案写作": "writing",
    "文案助手": "writing",
    "办公": "office",
    "办公处理": "office",
    "办公助手": "office",
    "桌面": "desktop",
    "桌面操作": "desktop",
    "控屏": "desktop",
    "综合": "general",
    "综合任务": "general",
}


def _norm(s: str) -> str:
    return re.sub(r"[\s_\-·()（）]+", "", (s or "").strip().lower())


def _build_alias_index(
    tools: list[dict[str, Any]],
    roles: dict[str, str] | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Return list of (normalized_alias, raw_alias, tool_dict) sorted longest-first."""
    entries: list[tuple[str, str, dict[str, Any]]] = []
    tool_by_id = {str(t.get("id") or "").lower(): t for t in tools if t.get("id")}

    for t in tools:
        tid = str(t.get("id") or "").strip().lower()
        if not tid:
            continue
        raw_aliases: list[str] = [tid]
        for k in ("short_name", "name"):
            v = str(t.get(k) or "").strip()
            if v:
                raw_aliases.append(v)
        for al in t.get("aliases") or []:
            s = str(al).strip()
            if s:
                raw_aliases.append(s)
        seen_n: set[str] = set()
        for raw in raw_aliases:
            n = _norm(raw)
            if len(n) >= 2 and n not in seen_n:
                seen_n.add(n)
                entries.append((n, raw, t))

    if roles:
        for role_alias, role_id in _ROLE_ALIAS_MAP.items():
            mapped_tid = str(roles.get(role_id) or "").strip().lower()
            if mapped_tid and mapped_tid in tool_by_id:
                entries.append((_norm(role_alias), role_alias, tool_by_id[mapped_tid]))

    # Sort longest normalized alias first so "deepseek" matches before "ds"
    entries.sort(key=lambda item: len(item[0]), reverse=True)
    return entries


def _match_exact_target(
    token: str,
    alias_index: list[tuple[str, str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    nt = _norm(token)
    if not nt:
        return []
    matched: dict[str, dict[str, Any]] = {}
    for na, _raw, tool in alias_index:
        if na == nt:
            matched[str(tool["id"])] = tool
    return list(matched.values())


def _match_prefix_target(
    rest: str,
    alias_index: list[tuple[str, str, dict[str, Any]]],
) -> tuple[list[dict[str, Any]], str]:
    """Match a tool alias strictly at the start of `rest`, returning (matched_tools, remainder)."""
    s = rest.strip()
    if not s:
        return [], ""
    low_s = s.lower()
    # Try matching raw aliases (case-insensitive) at string start, longest first
    by_raw_len = sorted(alias_index, key=lambda x: len(x[1]), reverse=True)
    best_len = 0
    matched: dict[str, dict[str, Any]] = {}
    for _na, raw, tool in by_raw_len:
        rl = raw.lower()
        if not rl:
            continue
        if low_s.startswith(rl):
            # Ensure ASCII word boundary so "codex" doesn't match "codexfoo"
            end = len(rl)
            if end < len(s) and rl[-1].isascii() and rl[-1].isalnum() and s[end].isascii() and s[end].isalnum():
                continue
            if len(rl) > best_len:
                best_len = len(rl)
                matched = {str(tool["id"]): tool}
            elif len(rl) == best_len:
                matched[str(tool["id"])] = tool
    if not matched:
        return [], s
    rem = s[best_len:].lstrip(" ，,。:：")
    rem = re.sub(r"^(?:帮我|替我|给我|来|去)\s*", "", rem).strip()
    return list(matched.values()), rem


def resolve_voice_intent(
    text: str,
    tools: list[dict[str, Any]],
    roles: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Classify a voice/text utterance conservatively without side effects.

    Returns dict with keys:
      - `kind`: "normal" | "switch_agent" | "oneshot_delegate" | "model_request"
                | "pc_command" | "stop_takeover" | "ambiguous"
      - `payload`: cleaned text to send (or original text for normal)
      - `target_agent`: matched tool id (if any)
      - `target_name`: matched tool short_name (if any)
      - `requested_model`: explicit model string (for `model_request`)
      - `changes_default`: bool (True ONLY for `switch_agent`)
      - `creates_task`: bool
      - `candidates`: list of candidate dicts when `kind == "ambiguous"`
      - `original_text`: original input
    """
    cleaned = (text or "").strip()
    base: dict[str, Any] = {
        "kind": "normal",
        "payload": cleaned,
        "target_agent": None,
        "target_name": None,
        "requested_model": None,
        "changes_default": False,
        "creates_task": bool(cleaned),
        "candidates": [],
        "original_text": cleaned,
    }
    if not cleaned:
        return base

    # 0. Strict quote / meta-editing guard: NEVER misinterpret text discussing a command!
    if _META_EDIT_PREFIX_RE.match(cleaned) or any(ch in cleaned for ch in _QUOTE_CHARS):
        # Allow PC command or stop only when NOT quoted; quotes in sentence mean content/editing!
        return base

    # 1. Stop / Takeover
    if _STOP_TAKEOVER_RE.match(cleaned):
        return {
            **base,
            "kind": "stop_takeover",
            "payload": "",
            "creates_task": False,
        }

    # 2. Direct PC command prefix ("控电脑，打开记事本")
    m_pc = _PC_CMD_RE.match(cleaned)
    if m_pc and m_pc.group(1).strip():
        return {
            **base,
            "kind": "pc_command",
            "payload": m_pc.group(1).strip(),
            "creates_task": False,
        }

    alias_index = _build_alias_index(tools, roles)

    # 3. Pure agent switch ("切换到 Codex" / "换成豆包") — NEVER creates a task!
    m_sw = _SWITCH_AGENT_RE.match(cleaned)
    if m_sw:
        tok = m_sw.group(1).strip()
        hits = _match_exact_target(tok, alias_index)
        if len(hits) == 1:
            t = hits[0]
            return {
                **base,
                "kind": "switch_agent",
                "payload": "",
                "target_agent": t["id"],
                "target_name": t.get("short_name") or t.get("name") or t["id"],
                "changes_default": True,
                "creates_task": False,
            }
        if len(hits) > 1:
            return {
                **base,
                "kind": "ambiguous",
                "payload": cleaned,
                "creates_task": False,
                "candidates": [
                    {"id": h["id"], "name": h.get("short_name") or h.get("name") or h["id"]}
                    for h in hits
                ],
            }
        # Unknown target -> do NOT guess; keep as normal text for user review
        return base

    # 4. Explicit "用模型 X ..." request (strictly requires model support check before dispatch)
    m_mod_exp = _MODEL_EXPLICIT_RE.match(cleaned)
    if m_mod_exp:
        model_id = m_mod_exp.group(1).strip()
        rem = m_mod_exp.group(2).strip()
        if model_id and len(rem) >= 2:
            return {
                **base,
                "kind": "model_request",
                "payload": rem,
                "requested_model": model_id,
                "changes_default": False,
                "creates_task": True,
            }

    # 5. One-shot delegation ("让豆包帮我润色这段文字" / "用 DeepSeek 检查刚才的方案")
    m_one = _ONESHOT_PREFIX_RE.match(cleaned)
    if m_one:
        rest = m_one.group(1).strip()
        hits, rem = _match_prefix_target(rest, alias_index)
        if len(hits) == 1 and len(rem) >= 2:
            t = hits[0]
            return {
                **base,
                "kind": "oneshot_delegate",
                "payload": rem,
                "target_agent": t["id"],
                "target_name": t.get("short_name") or t.get("name") or t["id"],
                "changes_default": False,
                "creates_task": True,
            }
        if len(hits) > 1 and len(rem) >= 2:
            return {
                **base,
                "kind": "ambiguous",
                "payload": rem,
                "creates_task": False,
                "candidates": [
                    {"id": h["id"], "name": h.get("short_name") or h.get("name") or h["id"]}
                    for h in hits
                ],
            }

    # 6. Implicit model-ID syntax ("用 gpt-5.4 审查这次修改" / "用 qwen3-vl:4b 分析")
    m_mod_imp = _MODEL_IMPLICIT_RE.match(cleaned)
    if m_mod_imp:
        cand_model = m_mod_imp.group(1).strip()
        rem = m_mod_imp.group(2).strip()
        if any(sep in cand_model for sep in ("-", ".", ":", "/")) and len(rem) >= 2:
            return {
                **base,
                "kind": "model_request",
                "payload": rem,
                "requested_model": cand_model,
                "changes_default": False,
                "creates_task": True,
            }

    return base
