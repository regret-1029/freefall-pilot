"""Freefall Brain control-channel RPC, task submission/follow-up, mode control, and E-Stop."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from ..stop_gate import ControlLockedError


class BrainControlMixin:
    """Provides loopback control-channel RPC, reconciliation, mode switching, task dispatch, and E-Stop."""

    async def control_call(self, op: str, **args: Any) -> Any:
        """Call freefall-brain's loopback TCP control server directly."""
        ep_path = self._control_file()
        if not ep_path.exists():
            raise RuntimeError(f"Brain control endpoint missing: {ep_path}")
        ep = json.loads(ep_path.read_text(encoding="utf-8"))
        port = int(ep["port"])
        token = str(ep["token"])
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port, limit=16 << 20),
            timeout=5.0,
        )
        try:
            req = {"op": op, "token": token, **args}
            writer.write(json.dumps(req).encode("utf-8") + b"\n")
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), timeout=15.0)
            if not raw:
                raise RuntimeError("Empty control response")
            resp = json.loads(raw.decode("utf-8"))
        finally:
            writer.close()
        if resp.get("offline"):
            raise RuntimeError("Brain has no active client session")
        if "error" in resp:
            raise ValueError(resp["error"])
        return resp.get("value")

    async def reconcile_now(self) -> dict[str, Any]:
        brain_tasks = await self.control_call("tasks")
        if not isinstance(brain_tasks, list):
            return {"active_diff": 0, "stale_marked": [], "external_added": [], "updated": []}
        res = self.ledger.reconcile_brain_tasks(brain_tasks)
        for ext in res["external_added"]:
            self.bus.publish(
                "task.external",
                local_id=ext["local_id"],
                freefall_id=ext["freefall_id"],
                source="external",
                text=ext["text"],
                state=ext["state"],
            )
        for st in res["stale_marked"]:
            self.bus.publish(
                "task.stale",
                local_id=st["local_id"],
                freefall_id=st["freefall_id"],
                source="pilot",
                text=st["text"],
                stale_reason=st["stale_reason"],
            )
        return res

    async def set_mode(self, mode: str, *, actor: str, source_ip: str | None = None) -> dict[str, Any]:
        gen = self.stop_gate.snapshot()
        if mode not in ("dry-run", "guide", "drive"):
            raise ValueError("mode must be dry-run, guide, or drive")
        if mode == "drive" and not self.cfg.allow_drive_mode:
            raise PermissionError("drive mode is disabled in config")
        if not self.connected:
            raise RuntimeError("Freefall brain is not connected")

        want_consent = mode == "drive"
        try:
            await self._ws_send_json("client.state", held=[], drive_consent=want_consent)
            await asyncio.wait_for(self.control_call("set_mode", mode=mode), timeout=10.0)
        except Exception:
            self.drive_consent = False
            self.mode = "dry-run"
            if self.connected and self._ws is not None:
                try:
                    await self._ws_send_json("client.state", held=[], drive_consent=False)
                except Exception:
                    pass
            raise

        if not self.stop_gate.is_valid(gen):
            self.drive_consent = False
            self.mode = "dry-run"
            if self.connected and self._ws is not None:
                try:
                    await self._ws_send_json("client.state", held=[], drive_consent=False)
                except Exception:
                    pass
            raise ControlLockedError("切换模式期间触发了急停，已自动回退到安全模式")

        self.drive_consent = want_consent
        self.mode = mode
        self.ledger.audit(
            actor=actor,
            action="set_mode",
            target=mode,
            risk="high" if mode == "drive" else "low",
            outcome="ok",
            source_ip=source_ip,
        )
        self.bus.publish("brain.mode", mode=self.mode, drive_consent=self.drive_consent)
        return {"mode": self.mode, "drive_consent": self.drive_consent}

    async def resume(self, *, actor: str = "mobile", source_ip: str | None = None) -> dict[str, Any]:
        """Explicitly unlock StopGate while keeping low permissions (dry-run)."""
        self.drive_consent = False
        self.mode = "dry-run"
        gen = self.stop_gate.resume()
        if self.connected and self._ws is not None:
            try:
                await self._ws_send_json("client.state", held=[], drive_consent=False)
            except Exception:
                pass
        return {"ok": True, "estop_locked": False, "generation": gen, "mode": self.mode}

    async def submit_task(
        self,
        text: str,
        *,
        mode: str | None = None,
        provider: str | None = None,
        parent_local_id: int | None = None,
        actor: str = "mobile",
        source_ip: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        gen = self.stop_gate.snapshot()
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Task text cannot be empty")
        if not self.connected:
            raise RuntimeError("Freefall brain is offline — check Freefall status")

        use_mode = mode or self.mode
        if use_mode == "drive" and not self.drive_consent:
            raise PermissionError("Drive mode requires explicit confirmation first")
        if use_mode not in ("dry-run", "guide", "drive"):
            raise ValueError(f"Unsupported mode: {use_mode}")

        self.last_said = ""
        await self.push_single_frame(force_brain=True)
        if not self.stop_gate.is_valid(gen):
            raise ControlLockedError("派发前触发了急停，已取消任务")

        rec = self.ledger.create_task(
            cleaned,
            mode=use_mode,
            provider=provider or self.provider,
            source="pilot",
            parent_local_id=parent_local_id,
            state="queued",
            actor=actor,
            request_id=request_id,
        )
        self._last_dispatched_local_id = rec["local_id"]
        self.power.acquire(f"task-{rec['local_id']}")

        try:
            call_args: dict[str, Any] = {"text": cleaned, "mode": use_mode}
            if provider:
                call_args["provider"] = provider
            if not self.stop_gate.is_valid(gen):
                raise ControlLockedError("派发前触发了急停，已取消任务")
            info = await self.control_call("run_task", **call_args)
            ff_id = int(info["task_id"]) if isinstance(info, dict) and info.get("task_id") is not None else None
            if not self.stop_gate.is_valid(gen):
                rec = self.ledger.update_task(
                    rec["local_id"],
                    freefall_id=ff_id,
                    state="stale_unknown",
                    outcome=None,
                    stale_reason="任务派发期间触发了急停，外部执行状态需核查",
                ) or rec
                self.power.release(f"task-{rec['local_id']}")
                return rec
            rec = self.ledger.update_task(
                rec["local_id"],
                freefall_id=ff_id,
                state=str(info.get("state") or "active") if isinstance(info, dict) else "active",
            ) or rec
        except ControlLockedError:
            self.power.release(f"task-{rec['local_id']}")
            self.ledger.update_task(rec["local_id"], state="stopped", outcome="stopped", reply="派发前已被急停拦截")
            raise
        except Exception as exc:
            self.power.release(f"task-{rec['local_id']}")
            self.ledger.update_task(rec["local_id"], state="failed", outcome="error", notes=[str(exc)])
            self.ledger.audit(
                actor=actor,
                action="task_submit",
                target=cleaned,
                outcome=f"error: {exc}",
                source_ip=source_ip,
            )
            raise

        self.ledger.audit(
            actor=actor,
            action="task_submit",
            target=cleaned,
            risk="medium" if use_mode == "drive" else "low",
            outcome="ok",
            source_ip=source_ip,
            detail={"local_id": rec["local_id"], "freefall_id": rec.get("freefall_id"), "mode": use_mode},
        )
        self.bus.publish(
            "task.created",
            local_id=rec["local_id"],
            freefall_id=rec.get("freefall_id"),
            source="pilot",
            parent_local_id=parent_local_id,
            text=cleaned,
            mode=use_mode,
            frame_seq=self._frame_seq,
        )
        return rec

    async def answer_task(
        self,
        local_id: int,
        answer: str,
        *,
        actor: str = "mobile",
        source_ip: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        orig = self.ledger.get_task(local_id)
        if orig is None:
            raise KeyError("task not found")
        if orig.get("outcome") != "needs_input":
            raise ValueError(f"Task #{local_id} does not need input (outcome={orig.get('outcome')})")
        cleaned_ans = answer.strip()
        if not cleaned_ans:
            raise ValueError("Answer cannot be empty")

        if request_id:
            existing = self.ledger.find_by_request_id(actor, request_id)
            if existing is not None:
                return existing

        notes_text = "\n".join(orig.get("notes") or [])
        followup = (
            f"继续之前的任务：{orig['text']}\n"
            f"你刚才的问题：{orig.get('question') or ''}\n"
            f"我的回答：{cleaned_ans}"
        )
        if notes_text:
            followup += f"\n此前记录：{notes_text[:400]}"

        new_rec = await self.submit_task(
            followup,
            mode=orig["mode"] if orig["mode"] == self.mode else self.mode,
            parent_local_id=local_id,
            actor=actor,
            source_ip=source_ip,
            request_id=request_id,
        )
        self.ledger.update_task(local_id, answer=cleaned_ans)
        self.ledger.audit(
            actor=actor,
            action="task_answer",
            target=f"task #{local_id} -> #{new_rec['local_id']}",
            outcome="ok",
            source_ip=source_ip,
            detail={"answer": cleaned_ans[:200]},
        )
        return new_rec

    async def emergency_stop(
        self,
        *,
        actor: str = "mobile",
        source_ip: str | None = None,
        publish_event: bool = True,
        already_tripped: bool = False,
    ) -> dict[str, Any]:
        """Multi-layer emergency stop with honest separation between local blocking and external confirmation."""
        t0 = time.monotonic()
        if not already_tripped:
            self.stop_gate.trip()
        released = self.executor.release_all()
        local_block_ms = int((time.monotonic() - t0) * 1000)
        via = "local_killswitch"

        for cid in list(self._pending_confirm_ids):
            self._pending_confirm_ids.discard(cid)
            self.ledger.resolve_confirm(cid, "cancelled", f"estop:{actor}")
            if self.connected and self._ws is not None:
                try:
                    await self._ws_send_json("confirm.reply", confirm_id=cid, approved=False)
                except Exception:
                    pass
            self.bus.publish("confirm.resolved", confirm_id=cid, kind="freefall", status="cancelled")

        active_freefall = self.ledger.list_active_pilot_tasks(agent="freefall")
        existing_stale_ff = self.ledger.list_stale_pilot_tasks(agent="freefall")
        managed_alive = bool(self.spawn_brain and self._proc is not None and self._proc.poll() is None)
        need_external_confirm = bool(active_freefall) or bool(existing_stale_ff) or self.connected or managed_alive

        t_ext0 = time.monotonic()
        stop_confirmed = False
        if self.connected and self._ws is not None:
            try:
                await self._ws_send_json("computer.input.nack", scope="escape", reason="pilot_estop")
                via = "ws_nack"
            except Exception:
                pass
            try:
                await asyncio.wait_for(self.control_call("stop"), timeout=1.5)
                via = "mcp_stop" if via == "local_killswitch" else "ws_nack+control"
                stop_confirmed = True
            except Exception:
                pass

        if stop_confirmed and self.connected:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                try:
                    tasks = await asyncio.wait_for(self.control_call("tasks"), timeout=0.6)
                    still_active = [t for t in (tasks or []) if t.get("state") == "active"]
                    if not still_active:
                        break
                except Exception:
                    stop_confirmed = False
                    break
                await asyncio.sleep(0.15)
            else:
                stop_confirmed = False

        if not stop_confirmed and self.spawn_brain and self._proc is not None and self._proc.poll() is None:
            killed = self._terminate_brain_process()
            await self._close_ws()
            if killed:
                stop_confirmed = True
                via = "kill_tree"

        confirm_ms = int((time.monotonic() - t_ext0) * 1000)

        unresolved_stale = [st for st in existing_stale_ff if not stop_confirmed]
        brain_confirmed = ((not need_external_confirm) or stop_confirmed) and (not unresolved_stale)
        task_receipts: list[dict[str, Any]] = []
        for st in unresolved_stale:
            task_receipts.append({
                "local_id": st["local_id"],
                "agent": "freefall",
                "status": "stale_unknown",
                "detail": st.get("stale_reason") or "先前急停未能确认外部状态，仍需核查电脑",
            })
        for active in active_freefall:
            self.power.release(f"task-{active['local_id']}")
            if brain_confirmed:
                self.ledger.update_task(active["local_id"], state="stopped", outcome="stopped")
                task_receipts.append({
                    "local_id": active["local_id"],
                    "agent": "freefall",
                    "status": "stopped",
                    "detail": "Freefall 已确认停止",
                })
            else:
                self.ledger.update_task(
                    active["local_id"],
                    state="stale_unknown",
                    outcome=None,
                    stale_reason="本机已拦截输入，但未能确认 Freefall 外部状态，请查看电脑核实",
                )
                task_receipts.append({
                    "local_id": active["local_id"],
                    "agent": "freefall",
                    "status": "stale_unknown",
                    "detail": "未能确认 Freefall 外部执行已停止",
                })

        if self.drive_consent or self.mode == "drive":
            self.drive_consent = False
            self.mode = "dry-run"
            if self.connected and self._ws is not None:
                try:
                    await self._ws_send_json("client.state", held=[], drive_consent=False)
                except Exception:
                    pass

        stop_status = "confirmed" if brain_confirmed else "partial"
        if not brain_confirmed and via == "local_killswitch":
            via = "local_only_unconfirmed"
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        result = {
            "ok": stop_status == "confirmed",
            "local_blocked": True,
            "stop_status": stop_status,
            "brain_stop_confirmed": brain_confirmed,
            "estop_locked": self.stop_gate.is_stopped,
            "via": via,
            "local_block_ms": local_block_ms,
            "confirm_ms": confirm_ms,
            "elapsed_ms": elapsed_ms,
            "released": released,
            "mode": self.mode,
            "tasks": task_receipts,
        }
        if publish_event:
            self.ledger.audit(
                actor=actor,
                action="emergency_stop",
                target="freefall",
                risk="high",
                outcome=f"{stop_status}:{via}",
                source_ip=source_ip,
                detail=result,
            )
            self.bus.publish("stop.result", **result)
        return result
