"""Local Ollama HTTP streaming chat adapter (zero API key, multi-turn, multimodal, StopGate-enforced)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time
import urllib.request
from typing import Any

import httpx

from ..stop_gate import ControlLockedError

logger = logging.getLogger("pilot.agents.ollama")

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"

_OLLAMA_CACHE_LOCK = threading.Lock()
_OLLAMA_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _pick_default_chat_model(models: list[str]) -> str:
    """Prefer conversational / vision-chat models over pure embedding models."""
    if not models:
        return ""
    chat_candidates = [
        m for m in models
        if not any(kw in m.lower() for kw in ("embed", "bge-", "nomic-embed", "mxbai-embed", "rerank"))
    ]
    pool = chat_candidates or models
    return pool[0]


def probe_ollama(base_url: str = DEFAULT_OLLAMA_URL, *, ttl_s: float = 12.0) -> dict[str, Any]:
    """Probe local Ollama HTTP daemon safely with short timeout and per-URL TTL cache (zero subprocesses!)."""
    norm_url = (base_url or DEFAULT_OLLAMA_URL).rstrip("/")
    now = time.monotonic()
    if ttl_s > 0:
        with _OLLAMA_CACHE_LOCK:
            cached = _OLLAMA_CACHE.get(norm_url)
            if cached is not None and (now - cached[0]) < ttl_s:
                return dict(cached[1])

    url = f"{norm_url}/api/tags"
    result: dict[str, Any]
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=0.7) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        models: list[str] = []
        for item in data.get("models") or []:
            name = str(item.get("name") or item.get("model") or "").strip()
            if name and name not in models:
                models.append(name)
        result = {
            "online": True,
            "base_url": norm_url,
            "models": models,
            "default_model": _pick_default_chat_model(models),
        }
    except Exception:
        result = {
            "online": False,
            "base_url": norm_url,
            "models": [],
            "default_model": "",
        }

    with _OLLAMA_CACHE_LOCK:
        _OLLAMA_CACHE[norm_url] = (now, dict(result))
    return dict(result)


class OllamaAdapterMixin:
    """Provides local Ollama streaming chat, multi-turn history, and StopGate cancellation for AgentRouter."""

    def _build_ollama_messages(
        self,
        text: str,
        *,
        parent_local_id: int | None,
        attachment_jpeg: bytes | None,
    ) -> list[dict[str, Any]]:
        history: list[dict[str, Any]] = []
        cur_id = parent_local_id
        visited: set[int] = set()
        # Walk up at most 8 turns of parent tasks to preserve coherent local multi-turn chat
        while cur_id is not None and cur_id not in visited and len(visited) < 8:
            visited.add(cur_id)
            rec = self.ledger.get_task(cur_id)
            if rec is None:
                break
            if rec.get("reply"):
                history.append({"role": "assistant", "content": str(rec["reply"])})
            if rec.get("text"):
                history.append({"role": "user", "content": str(rec["text"])})
            cur_id = rec.get("parent_local_id")
        history.reverse()

        user_msg: dict[str, Any] = {"role": "user", "content": text}
        if attachment_jpeg:
            user_msg["images"] = [base64.b64encode(attachment_jpeg).decode("ascii")]
        history.append(user_msg)
        return history

    async def _submit_ollama(
        self,
        text: str,
        *,
        attach_screenshot: bool,
        attachment_jpeg: bytes | None,
        parent_local_id: int | None,
        actor: str,
        source_ip: str | None,
        generation: int,
        request_id: str | None = None,
        requested_model: str | None = None,
        compare_group: str | None = None,
    ) -> dict[str, Any]:
        if not self.stop_gate.is_valid(generation):
            raise ControlLockedError("急停已拦截 Ollama 启动")

        if attach_screenshot and not attachment_jpeg:
            raise ValueError("附带截图前请先在界面预览并确认要发送的画面帧")

        base_url = getattr(self.cfg, "ollama_url", DEFAULT_OLLAMA_URL) or DEFAULT_OLLAMA_URL
        info = await asyncio.to_thread(probe_ollama, base_url, ttl_s=4.0)
        if not info.get("online"):
            raise RuntimeError("本机 Ollama 服务未运行（http://127.0.0.1:11434 无响应），请先启动 Ollama")

        models: list[str] = list(info.get("models") or [])
        ov_model = (self.orca.get_tool_override("ollama").get("configured_model") or "").strip() if hasattr(self, "orca") else ""
        chosen_model = (requested_model or "").strip() or ov_model or str(info.get("default_model") or "")
        if not chosen_model:
            raise RuntimeError("本机 Ollama 尚未拉取任何模型，请先运行 `ollama pull` 下载模型")
        if models and chosen_model not in models:
            # Allow matching without `:latest` suffix if exact prefix exists
            matched = next((m for m in models if m.split(":")[0] == chosen_model), None)
            if matched:
                chosen_model = matched
            elif requested_model:
                raise ValueError(f"本机 Ollama 未安装模型「{chosen_model}」（已安装：{', '.join(models[:6])}）")

        messages = self._build_ollama_messages(
            text,
            parent_local_id=parent_local_id,
            attachment_jpeg=attachment_jpeg if attach_screenshot else None,
        )

        rec = self.ledger.create_task(
            text,
            agent="ollama",
            session_id=f"ollama:{chosen_model}",
            mode="local-chat",
            provider=f"ollama:{chosen_model}",
            parent_local_id=parent_local_id,
            state="active",
            actor=actor,
            request_id=request_id,
            compare_group=compare_group,
        )
        local_id = rec["local_id"]
        self.power.acquire(f"ollama-{local_id}")
        self.ledger.audit(
            actor=actor,
            action="agent_submit",
            target=text[:200],
            risk="low",
            outcome="started",
            source_ip=source_ip,
            detail={"agent": "ollama", "local_id": local_id, "model": chosen_model, "screenshot": bool(attach_screenshot)},
        )
        self.bus.publish(
            "task.created",
            local_id=local_id,
            agent="ollama",
            source="pilot",
            parent_local_id=parent_local_id,
            text=text,
            mode="local-chat",
            compare_group=compare_group,
        )
        task = asyncio.create_task(
            self._run_ollama_stream(local_id, base_url.rstrip("/"), chosen_model, messages, generation),
            name=f"ollama-{local_id}",
        )
        self._running_tasks[local_id] = task
        return rec

    async def _run_ollama_stream(
        self,
        local_id: int,
        base_url: str,
        model: str,
        messages: list[dict[str, Any]],
        generation: int,
    ) -> None:
        buf_parts: list[str] = []
        last_push = 0.0
        actual_model = model
        try:
            if not self.stop_gate.is_valid(generation):
                self.ledger.update_task(local_id, state="stopped", outcome="stopped", reply="急停已拦截 Ollama 生成")
                self.bus.publish("task.stopped", local_id=local_id, agent="ollama", state="stopped", outcome="stopped")
                return

            payload = {"model": model, "messages": messages, "stream": True}
            timeout = httpx.Timeout(connect=5.0, read=180.0, write=15.0, pool=5.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream("POST", f"{base_url}/api/chat", json=payload) as resp:
                    if resp.status_code >= 400:
                        err_body = (await resp.aread()).decode("utf-8", errors="replace")[:300]
                        raise RuntimeError(f"Ollama HTTP {resp.status_code}: {err_body}")
                    async for raw_line in resp.aiter_lines():
                        if not self.stop_gate.is_valid(generation):
                            partial = "".join(buf_parts).strip()
                            self.ledger.update_task(
                                local_id,
                                state="stopped",
                                outcome="stopped",
                                reply=(partial + "\n\n[已急停中止]").strip() if partial else "急停已中止 Ollama 生成",
                            )
                            self.bus.publish("task.stopped", local_id=local_id, agent="ollama", state="stopped", outcome="stopped")
                            return
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            ev = json.loads(line)
                        except Exception:
                            continue
                        if ev.get("error"):
                            raise RuntimeError(str(ev["error"]))
                        ev_model = str(ev.get("model") or "").strip()
                        if ev_model and ev_model != actual_model:
                            actual_model = ev_model
                        msg = ev.get("message") or {}
                        piece = str(msg.get("content") or "")
                        if piece:
                            buf_parts.append(piece)
                            now = time.monotonic()
                            if now - last_push >= 0.14:
                                last_push = now
                                cur_text = "".join(buf_parts)
                                self.ledger.update_task(local_id, reply=cur_text)
                                self.bus.publish("task.say", local_id=local_id, agent="ollama", text=cur_text[-500:])
                        if ev.get("done"):
                            break

            if not self.stop_gate.is_valid(generation):
                self.ledger.update_task(local_id, state="stopped", outcome="stopped")
                self.bus.publish("task.stopped", local_id=local_id, agent="ollama", state="stopped", outcome="stopped")
                return

            if hasattr(self, "orca"):
                self.orca.record_runtime_model("ollama", actual_model)
            reply_text = "".join(buf_parts).strip() or "(Ollama 返回空内容)"
            self.ledger.update_task(
                local_id,
                provider=f"runtime:{actual_model}",
                state="done",
                outcome="completed",
                reply=reply_text,
            )
            self.bus.publish(
                "task.completed",
                local_id=local_id,
                agent="ollama",
                state="done",
                outcome="completed",
                model=actual_model,
                reply=reply_text[:400],
            )
            await self._notify(f"Ollama ({actual_model}) · 已回复", reply_text[:140], {"local_id": local_id, "kind": "completed"})
        except asyncio.CancelledError:
            partial = "".join(buf_parts).strip()
            self.ledger.update_task(
                local_id,
                state="stopped",
                outcome="stopped",
                reply=(partial + "\n\n[已急停中止]").strip() if partial else "急停已中止 Ollama 生成",
            )
            self.bus.publish("task.stopped", local_id=local_id, agent="ollama", state="stopped", outcome="stopped")
            raise
        except Exception as exc:
            err_msg = str(exc)[:300]
            self.ledger.update_task(
                local_id,
                state="failed",
                outcome="error",
                reply=err_msg,
                notes=[f"ollama_error: {err_msg}"],
            )
            self.bus.publish(
                "task.failed",
                local_id=local_id,
                agent="ollama",
                state="failed",
                outcome="error",
                error=err_msg,
                reply=err_msg,
            )
            await self._notify("Ollama · 生成失败", err_msg[:140], {"local_id": local_id, "kind": "failed"})
        finally:
            self._running_tasks.pop(local_id, None)
            self.power.release(f"ollama-{local_id}")
