"""Foreground-verified GUI window relay adapter mixin (DeepSeek / WorkBuddy / Doubao / GUI fallback)."""

from __future__ import annotations

import asyncio
from typing import Any


class GuiRelayAdapterMixin:
    """Dispatches tasks safely to desktop GUI AI apps with foreground verification and E-Stop fencing."""

    async def _submit_gui_relay(
        self,
        app_id: str,
        text: str,
        *,
        auto_send: bool,
        actor: str,
        source_ip: str | None,
        generation: int,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        # Register task BEFORE spawning worker thread so E-Stop sees it immediately
        rec = self.ledger.create_task(
            text,
            agent=app_id,
            mode="核验窗口自动发送" if auto_send else "仅复制到剪贴板",
            provider=f"gui:{app_id}",
            state="active",
            actor=actor,
            request_id=request_id,
        )
        local_id = rec["local_id"]
        desktop_lock = getattr(self, "_desktop_input_lock", None)
        if desktop_lock is not None:
            async with desktop_lock:
                if not self.stop_gate.is_valid(generation):
                    res = {"ok": False, "aborted": True, "message": "排队期间急停已拦截窗口发送"}
                else:
                    res = await asyncio.to_thread(
                        self.wake.relay_instruction,
                        app_id,
                        text,
                        auto_send=auto_send,
                        generation=generation,
                    )
        else:
            res = await asyncio.to_thread(
                self.wake.relay_instruction,
                app_id,
                text,
                auto_send=auto_send,
                generation=generation,
            )
        aborted = bool(res.get("aborted"))
        ok = bool(res.get("ok"))
        pasted = bool(res.get("pasted"))
        sent = bool(res.get("pasted_and_sent"))
        copied = bool(res.get("clipboard_copied"))
        reply_msg = str(res.get("message") or "")

        if aborted:
            state_val = "stopped"
            outcome_val = "stopped"
            evt_type = "task.stopped"
            audit_out = "aborted_estop"
        elif not ok:
            state_val = "failed"
            outcome_val = "error"
            evt_type = "task.failed"
            audit_out = "failed"
        elif sent:
            state_val = "done"
            outcome_val = "sent_unconfirmed"
            evt_type = "task.relayed"
            audit_out = "sent_unconfirmed"
        elif copied:
            state_val = "done"
            outcome_val = "copied"
            evt_type = "task.relayed"
            audit_out = "copied"
        else:
            state_val = "failed"
            outcome_val = "error"
            evt_type = "task.failed"
            audit_out = "failed"

        rec = self.ledger.update_task(
            local_id,
            state=state_val,
            outcome=outcome_val,
            reply=reply_msg,
            notes=[],
        ) or rec
        self.ledger.audit(
            actor=actor,
            action="gui_relay",
            target=f"{app_id}: {text[:200]}",
            risk="medium" if auto_send else "low",
            outcome=audit_out,
            source_ip=source_ip,
            detail={"pasted": pasted, "sent": sent, "aborted": aborted},
        )
        self.bus.publish(
            evt_type,
            local_id=local_id,
            agent=app_id,
            state=state_val,
            outcome=outcome_val,
            reply=reply_msg,
        )
        return rec
