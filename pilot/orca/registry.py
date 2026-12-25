"""Orca-inspired unified AI Tool Center, truthful capability discovery, role routing, and session selection.

Design invariants:
- Zero fake-online agents: every tool's `available` & `status` reflect real binary/API/install checks.
- Model provenance is strictly separated into:
    * `runtime_reported`       : runtime backend explicitly reported the active model ID
    * `configured_unconfirmed` : read from local config/override, not yet confirmed by runtime output
    * `app_managed_unknown`    : desktop GUI window-relay app whose active model cannot be read
- Per-host storage (`<data_dir>/orca_tools.json`): never hardcodes personal directories or drive letters.
- Server-confirmed agent selection per actor with monotonic `selection_version`.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

ORCA_ROLES: list[dict[str, Any]] = [
    {
        "id": "coding",
        "label": "编程开发",
        "description": "写代码、改仓库、跑测试与代码审查",
        "default_candidates": ["codex", "antigravity"],
    },
    {
        "id": "analysis",
        "label": "方案分析",
        "description": "深度思考、架构对比、长文推理",
        "default_candidates": ["gemini", "dsh", "codex", "antigravity", "ollama"],
    },
    {
        "id": "writing",
        "label": "文案写作",
        "description": "润色、改写、起草日常文字与总结",
        "default_candidates": ["doubao", "gemini", "dsh", "codex", "ollama"],
    },
    {
        "id": "office",
        "label": "办公处理",
        "description": "文档整理、表格与日常办公任务",
        "default_candidates": ["workbuddy", "codex", "doubao", "ollama"],
    },
    {
        "id": "desktop",
        "label": "桌面操作",
        "description": "看屏点鼠标打字、跨软件 GUI 操控",
        "default_candidates": ["freefall", "antigravity"],
    },
    {
        "id": "general",
        "label": "综合任务",
        "description": "默认兜底助手与通用问题处理",
        "default_candidates": ["antigravity", "gemini", "codex", "ollama", "doubao", "dsh", "workbuddy", "freefall"],
    },
]

DEFAULT_ALIASES: dict[str, list[str]] = {
    "codex": ["codex", "gpt", "chatgpt", "openai"],
    "antigravity": ["antigravity", "反重力", "agy"],
    "ollama": ["ollama", "本地模型", "本地ai", "本地大模型", "qwen"],
    "gemini": ["gemini", "谷歌", "google gemini", "双子座"],
    "dsh": ["deepseek", "dsh", "深度求索"],
    "workbuddy": ["workbuddy", "办公搭子"],
    "doubao": ["豆包", "doubao"],
    "freefall": ["freefall", "控屏", "视觉控屏"],
}

_TOML_MODEL_RE = re.compile(r'^\s*model\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)


def _read_codex_local_hints() -> tuple[str, str]:
    """Read local Codex CLI auth existence & configured model safely (never reads credentials!)."""
    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    auth_file = codex_home / "auth.json"
    auth_status = "logged_in" if (auth_file.exists() and auth_file.stat().st_size > 10) else "unknown"
    configured_model = ""
    cfg_toml = codex_home / "config.toml"
    if cfg_toml.exists():
        try:
            txt = cfg_toml.read_text(encoding="utf-8", errors="ignore")[:8192]
            m = _TOML_MODEL_RE.search(txt)
            if m:
                configured_model = m.group(1).strip()
        except Exception:
            pass
    return auth_status, configured_model


def _format_model_label(model_name: str | None, model_source: str) -> str:
    if model_source == "runtime_reported" and model_name:
        return f"本次使用 {model_name}"
    if model_source == "configured_unconfirmed":
        if model_name:
            return f"配置为 {model_name}（实际未确认）"
        return "模型未回传"
    return "模型由桌面应用决定"


class OrcaToolRegistry:
    """Manages per-host AI tool overrides, Orca roles, runtime model provenance, and confirmed selections."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._store_path = data_dir / "orca_tools.json"
        self._lock = threading.RLock()
        self._state: dict[str, Any] = {
            "tools": {},        # tool_id -> {enabled, custom_path, configured_model, aliases}
            "roles": {},        # role_id -> tool_id
            "custom_tools": {}, # tool_id -> {id, name, short_name, exe_path, aliases, role_desc}
            "serialize_same_workdir": True,
        }
        self._runtime_models: dict[str, str] = {}
        self._selections: dict[str, dict[str, Any]] = {}
        self._selection_version: int = 0
        self._last_probed_ts: str = ""
        self._cached_tools: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self._store_path.exists():
            return
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                for key in ("tools", "roles", "custom_tools"):
                    if isinstance(raw.get(key), dict):
                        self._state[key] = raw[key]
                if isinstance(raw.get("serialize_same_workdir"), bool):
                    self._state["serialize_same_workdir"] = raw["serialize_same_workdir"]
        except Exception:
            pass

    def _save(self) -> None:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self._store_path)

    # -- Runtime model evidence ---------------------------------------------

    def record_runtime_model(self, agent_id: str, model_name: str) -> None:
        clean = (model_name or "").strip()
        if not clean:
            return
        with self._lock:
            self._runtime_models[agent_id.strip().lower()] = clean

    def get_runtime_model(self, agent_id: str) -> str | None:
        with self._lock:
            return self._runtime_models.get(agent_id.strip().lower())

    # -- Overrides & custom tools -------------------------------------------

    def get_tool_override(self, tool_id: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._state["tools"].get(tool_id, {}))

    def update_tool_config(
        self,
        tool_id: str,
        *,
        enabled: bool | None = None,
        custom_path: str | None = None,
        configured_model: str | None = None,
        aliases: list[str] | None = None,
    ) -> dict[str, Any]:
        tid = tool_id.strip().lower()
        with self._lock:
            cur = dict(self._state["tools"].get(tid, {}))
            if enabled is not None:
                cur["enabled"] = bool(enabled)
            if custom_path is not None:
                cleaned = custom_path.strip().strip('"').strip("'")
                if cleaned:
                    p = Path(cleaned).expanduser()
                    if not p.exists():
                        raise ValueError(f"指定路径不存在：{cleaned}")
                    cur["custom_path"] = str(p.resolve())
                else:
                    cur.pop("custom_path", None)
            if configured_model is not None:
                cm = configured_model.strip()
                if cm:
                    cur["configured_model"] = cm
                else:
                    cur.pop("configured_model", None)
            if aliases is not None:
                clean_aliases = [str(a).strip() for a in aliases if str(a).strip()][:12]
                cur["aliases"] = clean_aliases
            self._state["tools"][tid] = cur
            self._save()
            return dict(cur)

    def add_custom_tool(
        self,
        *,
        name: str,
        exe_path: str,
        tool_id: str = "",
        aliases: list[str] | None = None,
        role_desc: str = "",
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("工具名称不能为空")
        clean_path = exe_path.strip().strip('"').strip("'")
        if not clean_path:
            raise ValueError("程序路径不能为空")
        p = Path(clean_path).expanduser()
        if not p.exists():
            raise ValueError(f"找不到程序文件：{clean_path}")
        raw_id = (tool_id or re.sub(r"[^a-z0-9_]+", "_", clean_name.lower())).strip("_")
        if not raw_id:
            raw_id = f"custom_{int(time.time())}"
        if raw_id in DEFAULT_ALIASES:
            raise ValueError(f"工具 ID「{raw_id}」与内置助手重名，请换一个名称")
        entry = {
            "id": raw_id,
            "name": clean_name,
            "short_name": clean_name[:16],
            "exe_path": str(p.resolve()),
            "aliases": [a.strip() for a in (aliases or [clean_name]) if a.strip()][:8],
            "role_desc": role_desc.strip() or "自定义启动入口（仅支持打开，不含自动输入）",
        }
        with self._lock:
            self._state["custom_tools"][raw_id] = entry
            self._save()
            return dict(entry)

    def remove_custom_tool(self, tool_id: str) -> bool:
        tid = tool_id.strip().lower()
        with self._lock:
            existed = self._state["custom_tools"].pop(tid, None) is not None
            if existed:
                self._state["tools"].pop(tid, None)
                self._save()
            return existed

    # -- Orca Role Allocation -----------------------------------------------

    def get_roles(self, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        tool_map = {str(t["id"]): t for t in tools}
        with self._lock:
            saved_roles = dict(self._state.get("roles") or {})
        out: list[dict[str, Any]] = []
        for role in ORCA_ROLES:
            rid = role["id"]
            chosen = saved_roles.get(rid, "")
            explicit = bool(chosen)
            if chosen and chosen not in tool_map:
                chosen = ""
                explicit = False
            if not chosen:
                for cand in role["default_candidates"]:
                    t = tool_map.get(cand)
                    if t and t.get("available"):
                        chosen = cand
                        break
            target = tool_map.get(chosen) if chosen else None
            out.append({
                "id": rid,
                "label": role["label"],
                "description": role["description"],
                "agent_id": chosen,
                "agent_name": (target.get("short_name") or target.get("name")) if target else "未分配",
                "available": bool(target and target.get("available")),
                "explicit": explicit,
            })
        return out

    def role_map(self, tools: list[dict[str, Any]]) -> dict[str, str]:
        return {r["id"]: r["agent_id"] for r in self.get_roles(tools) if r.get("agent_id")}

    def set_roles(self, updates: dict[str, str], tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        valid_role_ids = {r["id"] for r in ORCA_ROLES}
        valid_tool_ids = {str(t["id"]) for t in tools}
        with self._lock:
            cur = dict(self._state.get("roles") or {})
            for rid, tid in updates.items():
                if rid not in valid_role_ids:
                    raise ValueError(f"不支持的角色：{rid}")
                clean_tid = (tid or "").strip().lower()
                if not clean_tid:
                    cur.pop(rid, None)
                elif clean_tid not in valid_tool_ids:
                    raise ValueError(f"未知的工具：{clean_tid}")
                else:
                    cur[rid] = clean_tid
            self._state["roles"] = cur
            self._save()
        return self.get_roles(tools)

    @property
    def serialize_same_workdir(self) -> bool:
        with self._lock:
            return bool(self._state.get("serialize_same_workdir", True))

    def set_serialize_same_workdir(self, enabled: bool) -> bool:
        with self._lock:
            self._state["serialize_same_workdir"] = bool(enabled)
            self._save()
            return self._state["serialize_same_workdir"]

    # -- Truthful Tool Building ---------------------------------------------

    def build_tool_list(
        self,
        *,
        cfg: Any,
        codex_bin: Path | None,
        codex_sandbox: str,
        agy_mode: str,
        agy_info: dict[str, Any],
        wake_map: dict[str, dict[str, Any]],
        brain: Any,
        ollama_info: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Assemble the truthful, capability-matrix-backed list of all tools on this PC."""
        probed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self._lock:
            self._last_probed_ts = probed_at
            overrides = {k: dict(v) for k, v in (self._state.get("tools") or {}).items()}
            custom_tools = {k: dict(v) for k, v in (self._state.get("custom_tools") or {}).items()}
            rt_models = dict(self._runtime_models)

        def _aliases(tid: str) -> list[str]:
            ov = overrides.get(tid, {})
            if ov.get("aliases"):
                return list(ov["aliases"])
            return list(DEFAULT_ALIASES.get(tid, [tid]))

        def _enabled(tid: str) -> bool:
            return bool(overrides.get(tid, {}).get("enabled", True))

        # 1. Codex
        ov_codex = overrides.get("codex", {})
        eff_codex_bin = Path(ov_codex["custom_path"]) if ov_codex.get("custom_path") and Path(ov_codex["custom_path"]).exists() else codex_bin
        wd_raw = (getattr(cfg, "agent_workdir", "") or "").strip()
        wd_valid = bool(wd_raw) and Path(wd_raw).exists() and Path(wd_raw).is_dir()
        codex_auth, codex_cfg_model = _read_codex_local_hints()
        codex_rt_model = rt_models.get("codex")
        if codex_rt_model:
            codex_model, codex_msrc = codex_rt_model, "runtime_reported"
        elif ov_codex.get("configured_model") or codex_cfg_model:
            codex_model, codex_msrc = (ov_codex.get("configured_model") or codex_cfg_model), "configured_unconfirmed"
        else:
            codex_model, codex_msrc = None, "configured_unconfirmed"

        codex_en = _enabled("codex")
        if not codex_en:
            codex_status, codex_avail, codex_detail = "disabled", False, "已在工具中心停用"
        elif eff_codex_bin is None:
            codex_status, codex_avail, codex_detail = "not_installed", False, "未找到 codex.exe（安装并登录 Codex CLI 后可用）"
        elif not wd_valid:
            codex_status, codex_avail, codex_detail = "installed_needs_setup", False, "已检测到 codex.exe，请先在电脑端配置工作目录"
        else:
            codex_status, codex_avail, codex_detail = "ready", True, "原生直连（可看图、选模型、多轮续聊、可急停）"

        # 2. Antigravity — NEVER hardcoded available=True!
        ov_agy = overrides.get("antigravity", {})
        agy_custom = Path(ov_agy["custom_path"]) if ov_agy.get("custom_path") and Path(ov_agy["custom_path"]).exists() else None
        agy_wake = wake_map.get("antigravity") or {}
        agy_installed = bool(agy_wake.get("installed") or agy_wake.get("running") or agy_custom is not None)
        agy_en = _enabled("antigravity")
        agy_rt_model = rt_models.get("antigravity")
        if agy_mode in ("agy_cli", "conversation_api"):
            agy_can_read = True
            agy_can_stop = agy_mode == "agy_cli"
            agy_model = agy_rt_model or ov_agy.get("configured_model")
            agy_msrc = "runtime_reported" if agy_rt_model else "configured_unconfirmed"
        else:
            agy_can_read = False
            agy_can_stop = False
            agy_model = None
            agy_msrc = "app_managed_unknown"

        if not agy_en:
            agy_status, agy_avail, agy_detail = "disabled", False, "已在工具中心停用"
        elif agy_mode == "agy_cli":
            agy_status, agy_avail, agy_detail = "ready", True, "agy CLI 原生直连（可回传结果与急停）"
        elif agy_mode == "conversation_api":
            agy_status, agy_avail, agy_detail = "ready", True, "Conversation API 直连（远端会话急停需人工核查）"
        elif agy_installed:
            agy_status, agy_avail, agy_detail = "window_relay_ready", True, "安全核验窗口投递（结果请在电脑查看）"
        else:
            agy_status, agy_avail, agy_detail = "not_installed", False, "当前电脑未检测到 Antigravity"

        def _window_relay_tool(tid: str, name: str, short_name: str, role_desc: str) -> dict[str, Any]:
            ov = overrides.get(tid, {})
            custom_ok = bool(ov.get("custom_path") and Path(ov["custom_path"]).exists())
            wk = wake_map.get(tid) or {}
            inst = bool(wk.get("installed") or custom_ok)
            running = bool(wk.get("running"))
            en = _enabled(tid)
            if not en:
                st, av, det = "disabled", False, "已在工具中心停用"
            elif inst or running:
                st, av, det = "window_relay_ready", True, "核验窗口后投递（无法回传结果，请看电脑画面）"
            else:
                st, av, det = "not_installed", False, f"当前电脑未检测到 {short_name}"
            return {
                "id": tid,
                "name": name,
                "short_name": short_name,
                "role_desc": role_desc,
                "transport": "window_relay",
                "available": av,
                "enabled": en,
                "installed": inst or running,
                "running": running,
                "status": st,
                "auth_status": "not_applicable",
                "supports_screenshot": False,
                "supports_resume": False,
                "capabilities": {
                    "can_launch": inst or running,
                    "can_send": av,
                    "can_read_reply": False,
                    "can_select_model": False,
                    "can_attach_screenshot": False,
                    "can_resume": False,
                    "can_stop_confirm": False,
                },
                "model_name": None,
                "model_source": "app_managed_unknown",
                "model_label": _format_model_label(None, "app_managed_unknown"),
                "aliases": _aliases(tid),
                "custom_path": ov.get("custom_path", ""),
                "last_probed_at": probed_at,
                "detail": det,
            }

        # 5b. Local Ollama Direct HTTP Chat
        ol_en = _enabled("ollama")
        ov_ol = overrides.get("ollama", {})
        ol_data = ollama_info or {}
        ol_online = bool(ol_data.get("online"))
        ol_models: list[str] = list(ol_data.get("models") or [])
        ol_wake = wake_map.get("ollama") or {}
        ol_installed = bool(ol_online or ol_wake.get("installed") or ol_wake.get("running"))
        ol_rt_model = rt_models.get("ollama")
        ol_def_model = str(ov_ol.get("configured_model") or ol_data.get("default_model") or "")
        if ol_rt_model:
            ol_model, ol_msrc = ol_rt_model, "runtime_reported"
        elif ol_def_model:
            ol_model, ol_msrc = ol_def_model, "configured_unconfirmed"
        else:
            ol_model, ol_msrc = None, "configured_unconfirmed"

        if not ol_en:
            ol_status, ol_avail, ol_detail = "disabled", False, "已在工具中心停用"
        elif ol_online and ol_models:
            ol_status, ol_avail, ol_detail = "ready", True, f"本地直连流式对话（{len(ol_models)} 个本地模型，免 API Key、离线可用）"
        elif ol_online:
            ol_status, ol_avail, ol_detail = "installed_needs_setup", False, "Ollama 已运行，但尚未下载本地模型"
        elif ol_installed:
            ol_status, ol_avail, ol_detail = "offline", False, "已安装 Ollama，当前服务未启动"
        else:
            ol_status, ol_avail, ol_detail = "not_installed", False, "未检测到本机 Ollama（可选安装）"

        # 6. Freefall Brain
        ff_en = _enabled("freefall")
        ff_installed = bool(cfg.freefall_python().exists()) if hasattr(cfg, "freefall_python") else False
        ff_conn = bool(getattr(brain, "connected", False))
        ff_provider = getattr(brain, "provider", None) or ""
        if ff_conn and ff_provider:
            ff_model, ff_msrc = ff_provider, "runtime_reported"
        elif ff_provider:
            ff_model, ff_msrc = ff_provider, "configured_unconfirmed"
        else:
            ff_model, ff_msrc = None, "configured_unconfirmed"

        if not ff_en:
            ff_status, ff_avail, ff_detail = "disabled", False, "已在工具中心停用"
        elif ff_conn:
            ff_status, ff_avail, ff_detail = "ready", True, f"已连接（{_format_model_label(ff_model, ff_msrc)}）"
        elif ff_installed:
            ff_status, ff_avail, ff_detail = "offline", False, "已安装 Freefall Brain，当前未连接"
        else:
            ff_status, ff_avail, ff_detail = "not_installed", False, "未安装本地视觉模型（不影响手动控屏与其他云端助手）"

        tools: list[dict[str, Any]] = [
            {
                "id": "codex",
                "name": "GPT / Codex",
                "short_name": "Codex",
                "role_desc": "编程开发与深度分析 · 可看图、选模型、多轮追问",
                "transport": "cli_stream",
                "available": codex_avail,
                "enabled": codex_en,
                "installed": eff_codex_bin is not None,
                "running": bool((wake_map.get("chatgpt") or {}).get("running")),
                "status": codex_status,
                "auth_status": codex_auth,
                "supports_screenshot": True,
                "supports_resume": True,
                "sandbox": codex_sandbox,
                "capabilities": {
                    "can_launch": eff_codex_bin is not None,
                    "can_send": codex_avail,
                    "can_read_reply": codex_avail,
                    "can_select_model": codex_avail,
                    "can_attach_screenshot": codex_avail,
                    "can_resume": codex_avail,
                    "can_stop_confirm": True,
                },
                "model_name": codex_model,
                "model_source": codex_msrc,
                "model_label": _format_model_label(codex_model, codex_msrc),
                "aliases": _aliases("codex"),
                "custom_path": ov_codex.get("custom_path", ""),
                "last_probed_at": probed_at,
                "detail": codex_detail,
            },
            {
                "id": "antigravity",
                "name": "Antigravity",
                "short_name": "Antigravity",
                "role_desc": "综合调度 · 文件、工程与电脑工具",
                "transport": agy_mode,
                "available": agy_avail,
                "enabled": agy_en,
                "installed": agy_installed or agy_mode in ("agy_cli", "conversation_api"),
                "running": bool(agy_wake.get("running")),
                "status": agy_status,
                "auth_status": "logged_in" if agy_mode == "conversation_api" else "not_applicable",
                "supports_screenshot": False,
                "supports_resume": False,
                "capabilities": {
                    "can_launch": agy_installed or agy_mode in ("agy_cli", "conversation_api"),
                    "can_send": agy_avail,
                    "can_read_reply": agy_can_read and agy_avail,
                    "can_select_model": False,
                    "can_attach_screenshot": False,
                    "can_resume": False,
                    "can_stop_confirm": agy_can_stop,
                },
                "model_name": agy_model,
                "model_source": agy_msrc,
                "model_label": _format_model_label(agy_model, agy_msrc),
                "aliases": _aliases("antigravity"),
                "custom_path": ov_agy.get("custom_path", ""),
                "last_probed_at": probed_at,
                "detail": agy_detail,
            },
            _window_relay_tool("gemini", "Gemini（桌面端）", "Gemini", "Google 桌面助手 · 多模态问答与长文分析（窗口核验投递）"),
            _window_relay_tool("dsh", "DeepSeek（DSH 桌面）", "DeepSeek", "方案分析与深度思考 · 窗口核验投递"),
            _window_relay_tool("workbuddy", "WorkBuddy（办公搭子）", "WorkBuddy", "办公文档与表格处理 · 窗口核验投递"),
            _window_relay_tool("doubao", "豆包", "豆包", "文案写作与日常润色 · 窗口核验投递"),
            {
                "id": "ollama",
                "name": "Ollama（本地模型）",
                "short_name": "Ollama",
                "role_desc": "本地免费直连 · 流式聊天、多轮记忆、可切换本机模型",
                "transport": "ollama_http",
                "available": ol_avail,
                "enabled": ol_en,
                "installed": ol_installed,
                "running": ol_online,
                "status": ol_status,
                "auth_status": "not_applicable",
                "supports_screenshot": True,
                "supports_resume": True,
                "available_models": ol_models,
                "capabilities": {
                    "can_launch": ol_installed,
                    "can_send": ol_avail,
                    "can_read_reply": ol_avail,
                    "can_select_model": ol_avail,
                    "can_attach_screenshot": ol_avail,
                    "can_resume": ol_avail,
                    "can_stop_confirm": True,
                },
                "model_name": ol_model,
                "model_source": ol_msrc,
                "model_label": _format_model_label(ol_model, ol_msrc),
                "aliases": _aliases("ollama"),
                "custom_path": ov_ol.get("custom_path", ""),
                "last_probed_at": probed_at,
                "detail": ol_detail,
            },
            {
                "id": "freefall",
                "name": "Freefall（看屏操作）",
                "short_name": "Freefall",
                "role_desc": "看屏点鼠标打字 · 敏感操作先在手机审批",
                "transport": "ws_owner",
                "available": ff_avail,
                "enabled": ff_en,
                "installed": ff_installed or ff_conn,
                "running": ff_conn,
                "status": ff_status,
                "auth_status": "not_applicable",
                "mode": getattr(brain, "mode", "dry-run"),
                "provider": ff_provider,
                "supports_screenshot": True,
                "supports_resume": False,
                "capabilities": {
                    "can_launch": ff_installed or ff_conn,
                    "can_send": ff_avail,
                    "can_read_reply": ff_avail,
                    "can_select_model": False,
                    "can_attach_screenshot": ff_avail,
                    "can_resume": False,
                    "can_stop_confirm": True,
                },
                "model_name": ff_model,
                "model_source": ff_msrc,
                "model_label": _format_model_label(ff_model, ff_msrc),
                "aliases": _aliases("freefall"),
                "custom_path": overrides.get("freefall", {}).get("custom_path", ""),
                "last_probed_at": probed_at,
                "detail": ff_detail,
            },
        ]

        # Append user-registered custom tools (strictly honest launch-only capability!)
        for cid, centry in custom_tools.items():
            ov = overrides.get(cid, {})
            en = _enabled(cid)
            exe = ov.get("custom_path") or centry.get("exe_path") or ""
            exists = bool(exe and Path(exe).exists())
            st = "disabled" if not en else ("installed_launch_only" if exists else "not_installed")
            tools.append({
                "id": cid,
                "name": centry.get("name") or cid,
                "short_name": centry.get("short_name") or centry.get("name") or cid,
                "role_desc": centry.get("role_desc") or "自定义启动入口（仅打开）",
                "transport": "launch_only",
                "available": False,  # Launch-only tools cannot accept automated prompt dispatch
                "enabled": en,
                "installed": exists,
                "running": False,
                "status": st,
                "auth_status": "not_applicable",
                "supports_screenshot": False,
                "supports_resume": False,
                "capabilities": {
                    "can_launch": exists and en,
                    "can_send": False,
                    "can_read_reply": False,
                    "can_select_model": False,
                    "can_attach_screenshot": False,
                    "can_resume": False,
                    "can_stop_confirm": False,
                },
                "model_name": None,
                "model_source": "app_managed_unknown",
                "model_label": "仅支持启动应用",
                "aliases": ov.get("aliases") or centry.get("aliases") or [cid],
                "custom_path": exe,
                "last_probed_at": probed_at,
                "detail": "仅启动入口（未接入自动发送）" if exists else "程序路径不存在，请重新指定",
                "custom": True,
            })

        with self._lock:
            self._cached_tools = list(tools)
        return tools

    # -- Server-Confirmed Per-Actor Selection -------------------------------

    def select_agent(
        self,
        actor: str,
        agent_id: str,
        *,
        tools: list[dict[str, Any]],
        requested_model: str | None = None,
    ) -> tuple[bool, int, dict[str, Any]]:
        """Atomically confirm & persist an actor's target agent selection on the PC host."""
        tid = (agent_id or "").strip().lower()
        tool_map = {str(t["id"]): t for t in tools}
        target = tool_map.get(tid)
        if target is None:
            return False, 404, {"ok": False, "detail": f"未找到助手：{tid}"}
        if not target.get("enabled", True):
            return False, 409, {"ok": False, "detail": f"助手「{target['short_name']}」已在电脑端停用，保留原选择"}
        if not target.get("available"):
            return False, 409, {
                "ok": False,
                "detail": f"助手「{target['short_name']}」当前不可用（{target.get('detail') or target.get('status')}），保留原选择",
            }
        clean_model = (requested_model or "").strip() or None
        if clean_model and not bool((target.get("capabilities") or {}).get("can_select_model")):
            return False, 409, {
                "ok": False,
                "code": "model_selection_unsupported",
                "detail": f"助手「{target['short_name']}」不支持从手机指定模型（{target.get('model_label') or '由桌面应用决定'}）",
            }

        with self._lock:
            self._selection_version += 1
            ver = self._selection_version
            rec = {
                "actor": actor,
                "selected_agent": tid,
                "short_name": target.get("short_name") or tid,
                "selection_version": ver,
                "requested_model": clean_model,
                "model_name": clean_model or target.get("model_name"),
                "model_source": "configured_unconfirmed" if clean_model else target.get("model_source", "app_managed_unknown"),
                "model_label": (
                    f"已要求使用 {clean_model}（待运行确认）"
                    if clean_model
                    else target.get("model_label", "模型未回传")
                ),
                "target_available": True,
                "confirmed": True,
                "confirmed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            self._selections[actor] = rec
            return True, 200, {"ok": True, "selection": dict(rec)}

    def get_selection(self, actor: str, tools: list[dict[str, Any]], *, default_agent: str = "codex") -> dict[str, Any]:
        tool_map = {str(t["id"]): t for t in tools}
        with self._lock:
            cur = self._selections.get(actor)
            if cur is not None:
                snap = dict(cur)
                t = tool_map.get(snap["selected_agent"])
                snap["target_available"] = bool(t and t.get("available"))
                if t is not None:
                    snap["short_name"] = t.get("short_name") or snap["selected_agent"]
                    if not snap.get("requested_model"):
                        snap["model_name"] = t.get("model_name")
                        snap["model_source"] = t.get("model_source", "app_managed_unknown")
                        snap["model_label"] = t.get("model_label", "模型未回传")
                return snap

        # No explicit selection yet: pick default if available, else first available tool, else None (zero fake AI!)
        cand_id = default_agent if (default_agent in tool_map and tool_map[default_agent].get("available")) else ""
        if not cand_id:
            avail = next((t for t in tools if t.get("available")), None)
            cand_id = str(avail["id"]) if avail else ""
        t = tool_map.get(cand_id) if cand_id else None
        return {
            "actor": actor,
            "selected_agent": cand_id,
            "short_name": (t.get("short_name") or cand_id) if t else "无可用助手（仅控屏）",
            "selection_version": 0,
            "requested_model": None,
            "model_name": t.get("model_name") if t else None,
            "model_source": t.get("model_source", "app_managed_unknown") if t else "app_managed_unknown",
            "model_label": t.get("model_label", "") if t else "当前电脑未接入 AI，可正常手动控屏",
            "target_available": bool(t and t.get("available")),
            "confirmed": False,
            "confirmed_at": "",
        }
