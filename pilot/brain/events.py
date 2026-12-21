"""Freefall Brain WebSocket event handlers (task updates, safety confirms, computer commands)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ..ledger import PROTECTED_TERMINAL_STATES, normalize_freefall_outcome
from ..stop_gate import ControlLockedError

logger = logging.getLogger("pilot.brain")


class BrainEventsMixin:
    """Processes inbound Freefall WebSocket events and manages atomic Freefall confirmation replies."""

    async def _handle_brain_event(self, event: dict[str, Any]) -> None:
        etype = str(event.get("type") or "")
        d = event.get("data") or {}

        if etype == "computer.label.updated":
            self.label = str(d.get("label") or "")
            self.bus.publish("brain.label", label=self.label)

        elif etype == "say":
            text = str(d.get("text") or "").strip()
            if text:
                self.last_said = text
                active = self.ledger.list_active_pilot_tasks()
                local_id = active[-1]["local_id"] if active else self._last_dispatched_local_id
                if local_id is not None:
                    self.ledger.append_note(local_id, f"say: {text}")
                self.bus.publish("task.say", local_id=local_id, text=text)

        elif etype == "task.updated":
            await self._handle_task_updated(d)

        elif etype == "confirm.request":
            await self._handle_confirm_request(d)

        elif etype == "computer.safety.started":
            self.bus.publish(
                "safety.started",
                cmd_id=d.get("cmd_id"),
                target=d.get("target"),
                frame_seq=d.get("frame_seq"),
            )

        elif etype == "computer.safety.finished":
            self.ledger.audit(
                actor="freefall-gate",
                action="safety_verdict",
                target=str(d.get("cmd_id") or ""),
                risk=str(d.get("risk") or "unknown"),
                outcome=str(d.get("outcome") or ("withdrawn" if d.get("withdrawn") else "unknown")),
                detail=d,
            )
            self.bus.publish("safety.finished", **d)

        elif etype == "computer.commands":
            asyncio.create_task(self._handle_computer_commands(d))

        elif etype == "error":
            self.last_error = f"{d.get('code')}: {d.get('message')}"
            self.bus.publish("brain.error", code=d.get("code"), message=d.get("message"))

    async def _handle_task_updated(self, d: dict[str, Any]) -> None:
        ff_id = d.get("task_id")
        if ff_id is None:
            return
        ff_id = int(ff_id)
        b_state = str(d.get("state") or "active")
        b_notes = list(d.get("notes") or [])
        title = str(d.get("title") or "")

        rec = self.ledger.find_by_freefall_id(ff_id)
        if rec is None:
            if self._last_dispatched_local_id is not None:
                cand = self.ledger.get_task(self._last_dispatched_local_id)
                if cand and cand.get("freefall_id") is None:
                    rec = self.ledger.update_task(cand["local_id"], freefall_id=ff_id)
        if rec is None:
            rec = self.ledger.create_task(title, mode=self.mode, source="external", freefall_id=ff_id, state=b_state)
            self.bus.publish(
                "task.external",
                local_id=rec["local_id"],
                freefall_id=ff_id,
                source="external",
                text=title,
                state=b_state,
            )

        outcome: str | None = rec.get("outcome")
        question: str | None = rec.get("question")
        if b_state in ("done", "stopped"):
            try:
                info = await self.control_call("task_status", id=ff_id)
                if isinstance(info, dict):
                    outcome = info.get("outcome") or ("stopped" if b_state == "stopped" else "completed")
                    if info.get("notes"):
                        b_notes = list(info["notes"])
            except Exception:
                outcome = "stopped" if b_state == "stopped" else "completed"

            outcome = normalize_freefall_outcome(
                rec.get("mode"),
                b_state,
                outcome,
                rec.get("outcome"),
            )
            if outcome == "needs_input":
                question = self.last_said or (b_notes[-1] if b_notes else "Freefall 需要你补充信息")
            self.power.release(f"task-{rec['local_id']}")
        elif b_state == "active":
            self.power.acquire(f"task-{rec['local_id']}")

        prev_state = rec["state"]
        prev_outcome = rec.get("outcome")
        # Late completion/running events MUST NEVER overwrite a task already stopped, failed, or stale_unknown
        if prev_state in PROTECTED_TERMINAL_STATES and b_state != prev_state:
            return
        updated = self.ledger.update_task(
            rec["local_id"],
            state=b_state,
            outcome=outcome,
            question=question,
            notes=b_notes,
        ) or rec

        if b_state == "active" and prev_state != "active":
            self.bus.publish(
                "task.running",
                local_id=updated["local_id"],
                freefall_id=ff_id,
                source=updated["source"],
                parent_local_id=updated.get("parent_local_id"),
                text=updated["text"],
                notes=updated["notes"],
                frame_seq=self._frame_seq,
            )
        elif b_state == "done" and (prev_state != "done" or prev_outcome != outcome):
            if outcome == "needs_input":
                self.bus.publish(
                    "task.needs_input",
                    local_id=updated["local_id"],
                    freefall_id=ff_id,
                    source=updated["source"],
                    parent_local_id=updated.get("parent_local_id"),
                    text=updated["text"],
                    question=question,
                    notes=updated["notes"],
                    frame_seq=self._frame_seq,
                )
                if updated["source"] == "pilot":
                    await self._emit_notify(
                        "Freefall · 需要你回答",
                        question or updated["text"],
                        {"local_id": updated["local_id"], "kind": "needs_input"},
                    )
            elif outcome == "previewed":
                self.bus.publish(
                    "task.previewed",
                    local_id=updated["local_id"],
                    freefall_id=ff_id,
                    agent="freefall",
                    state="done",
                    outcome="previewed",
                    source=updated["source"],
                    parent_local_id=updated.get("parent_local_id"),
                    text=updated["text"],
                    notes=updated["notes"],
                    frame_seq=self._frame_seq,
                )
                if updated["source"] == "pilot":
                    await self._emit_notify(
                        "Freefall · 已演练（未操作电脑）",
                        updated["text"][:120],
                        {"local_id": updated["local_id"], "kind": "previewed"},
                    )
            else:
                self.bus.publish(
                    "task.completed",
                    local_id=updated["local_id"],
                    freefall_id=ff_id,
                    agent="freefall",
                    state="done",
                    outcome=outcome or "completed",
                    source=updated["source"],
                    parent_local_id=updated.get("parent_local_id"),
                    text=updated["text"],
                    notes=updated["notes"],
                    frame_seq=self._frame_seq,
                )
                if updated["source"] == "pilot":
                    summary = (updated["notes"][-1] if updated["notes"] else updated["text"])[:140]
                    await self._emit_notify(
                        "Freefall · 已收到回复",
                        summary,
                        {"local_id": updated["local_id"], "kind": "completed"},
                    )
        elif b_state == "stopped" and prev_state != "stopped":
            self.bus.publish(
                "task.stopped",
                local_id=updated["local_id"],
                freefall_id=ff_id,
                source=updated["source"],
                parent_local_id=updated.get("parent_local_id"),
                text=updated["text"],
                notes=updated["notes"],
                frame_seq=self._frame_seq,
            )
            if updated["source"] == "pilot":
                await self._emit_notify(
                    "Freefall · 已停止",
                    updated["text"][:120],
                    {"local_id": updated["local_id"], "kind": "stopped"},
                )

    async def _handle_confirm_request(self, d: dict[str, Any]) -> None:
        confirm_id = str(d.get("confirm_id") or "")
        if not confirm_id:
            return
        cmd_id = str(d.get("cmd_id") or "")
        summary = str(d.get("summary") or "Freefall 请求执行敏感操作")
        countdown_s = int(d.get("countdown_s") or 60)
        # Match confirm ONLY to Freefall tasks (never grab another agent's task!)
        ff_task_id = d.get("task_id")
        local_task_id: int | None = None
        if ff_task_id is not None:
            matched = self.ledger.find_by_freefall_id(int(ff_task_id))
            if matched and matched.get("agent") == "freefall":
                local_task_id = matched["local_id"]
        if local_task_id is None:
            active_ff = self.ledger.list_active_pilot_tasks(agent="freefall")
            if len(active_ff) == 1:
                local_task_id = active_ff[0]["local_id"]
            elif not active_ff and self._last_dispatched_local_id is not None:
                cand = self.ledger.get_task(self._last_dispatched_local_id)
                if cand and cand.get("agent") == "freefall" and cand.get("state") in ("queued", "active"):
                    local_task_id = cand["local_id"]

        self._pending_confirm_ids.add(confirm_id)
        rec = self.ledger.create_confirm(
            confirm_id,
            kind="freefall",
            summary=summary,
            countdown_s=countdown_s,
            local_task_id=local_task_id,
            cmd_id=cmd_id,
            detail={
                "frame_seq": self._frame_seq,
                "mode": self.mode,
                "agent": "freefall",
                "task_unverified": local_task_id is None,
            },
            generation=self.stop_gate.generation,
        )
        self.bus.publish(
            "confirm.required",
            confirm_id=confirm_id,
            kind="freefall",
            local_id=local_task_id,
            cmd_id=cmd_id,
            summary=summary,
            countdown_s=countdown_s,
            expires_at=rec["expires_at"],
            frame_seq=self._frame_seq,
        )
        await self._emit_notify(
            "Freefall · 需要你审批操作",
            f"{summary}（{countdown_s}s 超时自动拒绝）",
            {"confirm_id": confirm_id, "local_id": local_task_id, "kind": "confirm", "priority": "high"},
        )

    async def reply_freefall_confirm(
        self,
        confirm_id: str,
        approved: bool,
        *,
        actor: str,
        source_ip: str | None = None,
        expected_generation: int | None = None,
    ) -> dict[str, Any]:
        rec = self.ledger.get_confirm(confirm_id)
        if rec is None or rec["kind"] != "freefall":
            raise KeyError("confirm not found")

        status = "approved" if approved else "rejected"
        # Atomic single-winner claim + generation & expiry verification BEFORE sending confirm.reply!
        resolved = self.ledger.resolve_confirm(
            confirm_id,
            status,
            actor,
            require_unexpired=approved,
            expected_generation=expected_generation if approved else None,
        )
        if resolved is None:
            raise ValueError("确认项已被处理、已失效或已过期")

        self._pending_confirm_ids.discard(confirm_id)
        if self.connected and self._ws is not None:
            await self._ws_send_json("confirm.reply", confirm_id=confirm_id, approved=bool(approved))
        self.ledger.audit(
            actor=actor,
            action="freefall_confirm",
            target=rec["summary"],
            risk="high",
            outcome=status,
            source_ip=source_ip,
            detail={"confirm_id": confirm_id, "cmd_id": rec.get("cmd_id")},
        )
        self.bus.publish("confirm.resolved", confirm_id=confirm_id, kind="freefall", status=status)
        return resolved

    async def _handle_computer_commands(self, d: dict[str, Any]) -> None:
        cmds = d.get("cmds") or []
        results: list[dict[str, Any]] = []
        try:
            gen = self.stop_gate.snapshot()
        except ControlLockedError:
            gen = None

        for item in cmds:
            if gen is None or not self.stop_gate.is_valid(gen):
                results.append({
                    "cmd_id": str(item.get("cmd_id") or ""),
                    "ok": False,
                    "error": "stopped by emergency stop",
                    "at": time.monotonic(),
                })
                continue
            seq = item.get("frame_seq") or item.get("seq")
            with self._viewport_lock:
                frame = self._frames_by_seq.get(int(seq)) if seq is not None else self._latest_frame
                if frame is None:
                    frame = self._latest_frame
            item_mode = str(item.get("mode") or self.mode)
            is_live = (item_mode == "drive") and self.drive_consent and (self.mode == "drive")
            res = await self.executor.execute_wire_item(item, frame, live=is_live, generation=gen)
            results.append(res)
            self.bus.publish(
                "command.executed",
                cmd_id=item.get("cmd_id"),
                line=item.get("line"),
                live=is_live,
                ok=res.get("ok"),
                error=res.get("error"),
            )
            if is_live and res.get("ok") and self.stop_gate.is_valid(gen):
                await asyncio.sleep(0.08)
                if self.stop_gate.is_valid(gen):
                    await self.push_single_frame(force_brain=True)

        if self.connected and self._ws is not None and results:
            try:
                await self._ws_send_json("computer.command.results", results=results)
            except Exception as exc:
                logger.warning("Failed to send computer.command.results: %s", exc)
