"""Unit tests for SQLite task/confirm/device/audit ledger and reconciliation."""

from __future__ import annotations

import time
from pathlib import Path

from pilot.ledger import Ledger


def test_task_lifecycle_and_reconciliation(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "pilot.sqlite")
    try:
        t1 = ledger.create_task("open notepad", mode="dry-run", freefall_id=101, state="active")
        t2 = ledger.create_task("check mail", mode="dry-run", freefall_id=102, state="active")
        assert t1["source"] == "pilot"

        # Brain reports t1 completed, t2 missing (brain restarted/reconnected?), and external task 999
        res = ledger.reconcile_brain_tasks([
            {"task_id": 101, "title": "open notepad", "state": "done", "outcome": "completed", "notes": ["done"]},
            {"task_id": 999, "title": "user typed locally", "state": "active", "outcome": None, "notes": []},
        ])
        assert res["active_diff"] == 0
        assert len(res["stale_marked"]) == 1
        assert res["stale_marked"][0]["local_id"] == t2["local_id"]
        assert res["stale_marked"][0]["state"] == "stale_unknown"

        assert len(res["external_added"]) == 1
        assert res["external_added"][0]["source"] == "external"
        assert res["external_added"][0]["freefall_id"] == 999

        # External task must not trigger active_diff on next reconcile
        res2 = ledger.reconcile_brain_tasks([
            {"task_id": 101, "title": "open notepad", "state": "done", "outcome": "completed", "notes": ["done"]},
            {"task_id": 999, "title": "user typed locally", "state": "active", "outcome": None, "notes": []},
        ])
        assert res2["active_diff"] == 0
        assert res2["external_added"] == []
        assert res2["stale_marked"] == []
    finally:
        ledger.close()


def test_invites_devices_and_revocation(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "pilot.sqlite")
    try:
        ledger.create_invite("inv-once", ttl_s=60)
        assert ledger.consume_invite("inv-once") is True
        # Single-use invite must fail second time
        assert ledger.consume_invite("inv-once") is False

        ledger.create_invite("inv-expired", ttl_s=-5)
        assert ledger.consume_invite("inv-expired") is False

        dev = ledger.register_device("dev_1", "OnePlus", "raw-secret-token")
        assert dev["device_id"] == "dev_1"
        authed = ledger.authenticate_device("raw-secret-token")
        assert authed is not None and authed["name"] == "OnePlus"

        assert ledger.revoke_device("dev_1") is True
        assert ledger.authenticate_device("raw-secret-token") is None
    finally:
        ledger.close()


def test_confirm_single_resolution_and_expiry(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "pilot.sqlite")
    try:
        c = ledger.create_confirm("c1", kind="freefall", summary="send email", countdown_s=30)
        assert c["status"] == "pending"
        assert len(ledger.list_pending_confirms()) == 1

        r1 = ledger.resolve_confirm("c1", "approved", "dev_1")
        assert r1 is not None and r1["status"] == "approved"
        # Second resolution must be rejected atomically
        assert ledger.resolve_confirm("c1", "rejected", "dev_2") is None

        # Expiry cleanup
        ledger.create_confirm("c2", kind="command", summary="shutdown", countdown_s=5)
        ledger._conn.execute("UPDATE confirms SET expires_at = ? WHERE confirm_id = 'c2'", (time.time() - 1,))
        ledger._conn.commit()
        assert ledger.list_pending_confirms() == []
        assert ledger.get_confirm("c2")["status"] == "expired"  # type: ignore[index]
    finally:
        ledger.close()
