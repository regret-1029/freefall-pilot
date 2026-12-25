"""SQLite ledger for tasks, remote confirmations, paired devices, and audit logs."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


_UNSET: Any = object()

PROTECTED_TERMINAL_STATES: frozenset[str] = frozenset({"stopped", "stale_unknown", "failed"})


def normalize_freefall_outcome(
    mode: str | None,
    state: str,
    raw_outcome: str | None,
    existing_outcome: str | None = None,
) -> str | None:
    """Single authoritative outcome normalizer shared by WS updates and periodic reconcile.

    Ensures dry-run / guide tasks are NEVER upgraded to `completed`, stopped tasks stay
    `stopped`, and stale_unknown tasks have `NULL` outcome.
    """
    if state == "stale_unknown":
        return None
    if state == "stopped":
        return "stopped"
    if state == "failed":
        return "error"
    if state == "done":
        if raw_outcome == "needs_input" or existing_outcome == "needs_input":
            return "needs_input"
        if (mode or "").lower() in ("dry-run", "guide") or existing_outcome == "previewed":
            if raw_outcome in (None, "", "completed", "previewed"):
                return "previewed"
        return raw_outcome or existing_outcome or "completed"
    return raw_outcome


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS tasks (
    local_id INTEGER PRIMARY KEY AUTOINCREMENT,
    freefall_id INTEGER,
    agent TEXT NOT NULL DEFAULT 'freefall',     -- freefall|codex|antigravity|dsh|workbuddy|doubao
    session_id TEXT,                            -- thread_id / conversationId for multi-turn resume
    source TEXT NOT NULL DEFAULT 'pilot',       -- 'pilot' | 'external'
    parent_local_id INTEGER,
    text TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'dry-run',
    provider TEXT,
    state TEXT NOT NULL DEFAULT 'queued',       -- queued|active|done|stopped|stale_unknown|failed
    outcome TEXT,                               -- completed|needs_input|stopped|error|NULL
    question TEXT,
    reply TEXT,
    notes_json TEXT NOT NULL DEFAULT '[]',
    answer TEXT,
    stale_reason TEXT,
    created_ts TEXT NOT NULL,
    updated_ts TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_freefall_id ON tasks(freefall_id);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);

CREATE TABLE IF NOT EXISTS confirms (
    confirm_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,                         -- 'freefall' | 'command' | 'mode'
    local_task_id INTEGER,
    cmd_id TEXT,
    summary TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',     -- pending|approved|rejected|expired|cancelled
    countdown_s INTEGER NOT NULL DEFAULT 60,
    created_ts TEXT NOT NULL,
    expires_at REAL NOT NULL,
    resolved_ts TEXT,
    resolved_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_confirms_status ON confirms(status);

CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_ts TEXT NOT NULL,
    last_seen_ts TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS invites (
    invite_hash TEXT PRIMARY KEY,
    created_ts TEXT NOT NULL,
    expires_at REAL NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    risk TEXT NOT NULL DEFAULT 'low',
    outcome TEXT NOT NULL,
    source_ip TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}'
);
"""


class Ledger:
    """Thread-safe SQLite store for pilot state and audit trail."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            self._migrate_columns()
            self._conn.commit()

    def _migrate_columns(self) -> None:
        tcols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(tasks)").fetchall()}
        if "agent" not in tcols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN agent TEXT NOT NULL DEFAULT 'freefall'")
        if "session_id" not in tcols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN session_id TEXT")
        if "reply" not in tcols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN reply TEXT")
        if "request_id" not in tcols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN request_id TEXT")
        if "actor" not in tcols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN actor TEXT")
        if "compare_group" not in tcols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN compare_group TEXT")
        if "worktree_path" not in tcols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN worktree_path TEXT")
        if "worktree_branch" not in tcols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN worktree_branch TEXT")
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_actor_req ON tasks(actor, request_id) WHERE request_id IS NOT NULL"
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_compare_group ON tasks(compare_group)")
        ccols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(confirms)").fetchall()}
        if "generation" not in ccols:
            self._conn.execute("ALTER TABLE confirms ADD COLUMN generation INTEGER NOT NULL DEFAULT 0")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- Tasks --------------------------------------------------------------

    def _row_to_task(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        try:
            d["notes"] = json.loads(d.pop("notes_json", "[]"))
        except Exception:
            d["notes"] = []
        return d

    def create_task(
        self,
        text: str,
        *,
        agent: str = "freefall",
        session_id: str | None = None,
        mode: str = "dry-run",
        provider: str | None = None,
        source: str = "pilot",
        parent_local_id: int | None = None,
        freefall_id: int | None = None,
        state: str = "queued",
        actor: str | None = None,
        request_id: str | None = None,
        compare_group: str | None = None,
        worktree_path: str | None = None,
        worktree_branch: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        req_clean = request_id.strip() if isinstance(request_id, str) and request_id.strip() else None
        cmp_clean = compare_group.strip() if isinstance(compare_group, str) and compare_group.strip() else None
        with self._lock:
            try:
                cur = self._conn.execute(
                    """
                    INSERT INTO tasks
                      (freefall_id, agent, session_id, source, parent_local_id, text, mode, provider, state, actor, request_id, compare_group, worktree_path, worktree_branch, created_ts, updated_ts)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        freefall_id,
                        agent,
                        session_id,
                        source,
                        parent_local_id,
                        text,
                        mode,
                        provider,
                        state,
                        actor,
                        req_clean,
                        cmp_clean,
                        worktree_path,
                        worktree_branch,
                        now,
                        now,
                    ),
                )
                self._conn.commit()
                return self.get_task(int(cur.lastrowid))  # type: ignore[return-value]
            except sqlite3.IntegrityError:
                if req_clean and actor:
                    existing = self.find_by_request_id(actor, req_clean)
                    if existing is not None:
                        return existing
                raise

    def find_by_request_id(self, actor: str, request_id: str) -> dict[str, Any] | None:
        req_clean = request_id.strip()
        if not req_clean:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE actor = ? AND request_id = ? LIMIT 1",
                (actor, req_clean),
            ).fetchone()
            return self._row_to_task(row)

    def get_task(self, local_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE local_id = ?", (local_id,)).fetchone()
            return self._row_to_task(row)

    def find_by_freefall_id(self, freefall_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE freefall_id = ? ORDER BY local_id DESC LIMIT 1",
                (freefall_id,),
            ).fetchone()
            return self._row_to_task(row)

    def update_task(
        self,
        local_id: int,
        *,
        freefall_id: Any = _UNSET,
        session_id: Any = _UNSET,
        provider: Any = _UNSET,
        state: Any = _UNSET,
        outcome: Any = _UNSET,
        question: Any = _UNSET,
        reply: Any = _UNSET,
        notes: Any = _UNSET,
        answer: Any = _UNSET,
        stale_reason: Any = _UNSET,
        compare_group: Any = _UNSET,
        worktree_path: Any = _UNSET,
        worktree_branch: Any = _UNSET,
    ) -> dict[str, Any] | None:
        fields: list[str] = []
        values: list[Any] = []
        if freefall_id is not _UNSET:
            fields.append("freefall_id = ?")
            values.append(freefall_id)
        if session_id is not _UNSET:
            fields.append("session_id = ?")
            values.append(session_id)
        if provider is not _UNSET:
            fields.append("provider = ?")
            values.append(provider)
        if state is not _UNSET:
            fields.append("state = ?")
            values.append(state)
        if outcome is not _UNSET:
            fields.append("outcome = ?")
            values.append(outcome)
        if question is not _UNSET:
            fields.append("question = ?")
            values.append(question)
        if reply is not _UNSET:
            fields.append("reply = ?")
            values.append(reply)
        if notes is not _UNSET:
            fields.append("notes_json = ?")
            values.append(json.dumps(notes if notes is not None else [], ensure_ascii=False))
        if answer is not _UNSET:
            fields.append("answer = ?")
            values.append(answer)
        if stale_reason is not _UNSET:
            fields.append("stale_reason = ?")
            values.append(stale_reason)
        if compare_group is not _UNSET:
            fields.append("compare_group = ?")
            values.append(compare_group)
        if worktree_path is not _UNSET:
            fields.append("worktree_path = ?")
            values.append(worktree_path)
        if worktree_branch is not _UNSET:
            fields.append("worktree_branch = ?")
            values.append(worktree_branch)
        if not fields:
            return self.get_task(local_id)
        fields.append("updated_ts = ?")
        values.append(utc_now_iso())
        values.append(local_id)
        with self._lock:
            self._conn.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE local_id = ?", values)
            self._conn.commit()
            return self.get_task(local_id)

    def append_note(self, local_id: int, note: str) -> dict[str, Any] | None:
        with self._lock:
            task = self.get_task(local_id)
            if not task:
                return None
            notes = list(task["notes"])
            if note and (not notes or notes[-1] != note):
                notes.append(note)
            return self.update_task(local_id, notes=notes)

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tasks ORDER BY local_id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
            return [self._row_to_task(r) for r in rows if r is not None]

    def list_compare_group(self, group_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tasks WHERE compare_group = ? ORDER BY local_id ASC",
                (group_id,),
            ).fetchall()
            return [self._row_to_task(r) for r in rows if r is not None]

    def list_active_pilot_tasks(self, agent: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if agent is not None:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE source = 'pilot' AND agent = ? AND state IN ('queued', 'active') ORDER BY local_id ASC",
                    (agent,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE source = 'pilot' AND state IN ('queued', 'active') ORDER BY local_id ASC"
                ).fetchall()
            return [self._row_to_task(r) for r in rows if r is not None]

    def list_stale_pilot_tasks(self, agent: str | None = None) -> list[dict[str, Any]]:
        """List pilot tasks currently in `stale_unknown` (unverified external stop/disconnect)."""
        with self._lock:
            if agent is not None:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE source = 'pilot' AND agent = ? AND state = 'stale_unknown' ORDER BY local_id ASC",
                    (agent,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE source = 'pilot' AND state = 'stale_unknown' ORDER BY local_id ASC"
                ).fetchall()
            return [self._row_to_task(r) for r in rows if r is not None]

    def acknowledge_stale_task(
        self,
        local_id: int,
        *,
        resolution: str = "verified",
        actor: str = "mobile",
        note: str = "",
    ) -> dict[str, Any] | None:
        """Mark a `stale_unknown` task as manually inspected by the user so future E-Stops can confirm cleanly."""
        res = resolution.strip().lower()
        if res not in ("verified", "stopped"):
            raise ValueError("resolution must be 'verified' or 'stopped'")
        with self._lock:
            cur = self.get_task(local_id)
            if cur is None:
                raise KeyError("task not found")
            if cur["state"] != "stale_unknown":
                raise ValueError(f"任务 #{local_id} 当前状态为 {cur['state']}，无需核查确认")
            notes = list(cur.get("notes") or [])
            msg = f"用户已人工核查（{res}，by {actor}）" + (f"：{note.strip()[:200]}" if note.strip() else "")
            notes.append(msg)
            new_state = "stopped" if res == "stopped" else "done"
            new_outcome = "stopped" if res == "stopped" else "acknowledged"
            return self.update_task(
                local_id,
                state=new_state,
                outcome=new_outcome,
                stale_reason=None,
                notes=notes[-20:],
            )

    def mark_active_tasks_stale(self, reason: str, *, agent: str = "freefall") -> list[dict[str, Any]]:
        """Mark all in-flight tasks for an agent as stale_unknown on disconnect (never auto-resubmit)."""
        now = utc_now_iso()
        with self._lock:
            rows = self._conn.execute(
                "SELECT local_id FROM tasks WHERE agent = ? AND state IN ('queued', 'active')",
                (agent,),
            ).fetchall()
            ids = [int(r["local_id"]) for r in rows]
            if ids:
                self._conn.execute(
                    """
                    UPDATE tasks
                    SET state = 'stale_unknown', outcome = NULL, stale_reason = ?, updated_ts = ?
                    WHERE agent = ? AND state IN ('queued', 'active')
                    """,
                    (reason, now, agent),
                )
                self._conn.commit()
            return [t for lid in ids if (t := self.get_task(lid)) is not None]

    def reconcile_brain_tasks(self, brain_tasks: list[dict[str, Any]]) -> dict[str, Any]:
        """Reconcile brain's tasks() list with pilot's ledger.

        Returns counts & changed tasks:
        - pilot active IDs missing from brain -> marked stale_unknown (never auto-resubmitted)
        - brain tasks unknown to ledger -> recorded as source='external' (excluded from diff)
        - pilot active IDs matched -> updated with authoritative state/outcome/notes
        """
        brain_by_id = {int(t["task_id"]): t for t in brain_tasks if t.get("task_id") is not None}
        stale_marked: list[dict[str, Any]] = []
        external_added: list[dict[str, Any]] = []
        updated: list[dict[str, Any]] = []

        with self._lock:
            active_pilot = self.list_active_pilot_tasks(agent="freefall")
            for local in active_pilot:
                ff_id = local.get("freefall_id")
                if ff_id is None:
                    continue
                if ff_id not in brain_by_id:
                    st = self.update_task(
                        local["local_id"],
                        state="stale_unknown",
                        outcome=None,
                        stale_reason="task_id missing from brain session after reconnect or restart",
                    )
                    if st:
                        stale_marked.append(st)

            for ff_id, bt in brain_by_id.items():
                existing = self.find_by_freefall_id(ff_id)
                b_state = str(bt.get("state") or "active")
                b_outcome_raw = bt.get("outcome")
                b_notes = list(bt.get("notes") or [])
                if existing is None:
                    ext_mode = str(bt.get("mode") or "unknown")
                    norm_out = normalize_freefall_outcome(ext_mode, b_state, b_outcome_raw)
                    ext = self.create_task(
                        str(bt.get("title") or f"external task #{ff_id}"),
                        mode=ext_mode,
                        source="external",
                        freefall_id=ff_id,
                        state=b_state,
                    )
                    ext = self.update_task(
                        ext["local_id"],
                        outcome=norm_out,
                        notes=b_notes,
                    ) or ext
                    external_added.append(ext)
                else:
                    if existing.get("agent") != "freefall":
                        continue
                    # Protected terminal states MUST NEVER be regressed/overwritten by periodic reconcile!
                    if existing["state"] in PROTECTED_TERMINAL_STATES:
                        continue
                    norm_out = normalize_freefall_outcome(
                        existing.get("mode"),
                        b_state,
                        b_outcome_raw,
                        existing.get("outcome"),
                    )
                    if existing["state"] == "done" and b_state in ("active", "queued"):
                        continue
                    changed = (
                        existing["state"] != b_state
                        or existing["outcome"] != norm_out
                        or existing["notes"] != b_notes
                    )
                    if changed:
                        upd = self.update_task(
                            existing["local_id"],
                            state=b_state,
                            outcome=norm_out,
                            notes=b_notes,
                        )
                        if upd:
                            updated.append(upd)

        active_pilot_ids = {
            t["freefall_id"]
            for t in self.list_active_pilot_tasks(agent="freefall")
            if t.get("freefall_id") is not None
        }
        brain_active_pilot_ids = {
            ff_id
            for ff_id, bt in brain_by_id.items()
            if (rec := self.find_by_freefall_id(ff_id)) is not None
            and rec["source"] == "pilot"
            and bt.get("state") in ("queued", "active")
        }
        return {
            "active_diff": len(active_pilot_ids.symmetric_difference(brain_active_pilot_ids)),
            "stale_marked": stale_marked,
            "external_added": external_added,
            "updated": updated,
        }

    # -- Confirmations ------------------------------------------------------

    def _row_to_confirm(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        try:
            d["detail"] = json.loads(d.pop("detail_json", "{}"))
        except Exception:
            d["detail"] = {}
        return d

    def create_confirm(
        self,
        confirm_id: str,
        *,
        kind: str,
        summary: str,
        countdown_s: int = 60,
        local_task_id: int | None = None,
        cmd_id: str | None = None,
        detail: dict[str, Any] | None = None,
        generation: int = 0,
    ) -> dict[str, Any]:
        now_iso = utc_now_iso()
        expires_at = time.time() + max(5, countdown_s)
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO confirms
                  (confirm_id, kind, local_task_id, cmd_id, summary, detail_json, status, countdown_s, generation, created_ts, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
                """,
                (
                    confirm_id,
                    kind,
                    local_task_id,
                    cmd_id,
                    summary,
                    json.dumps(detail or {}, ensure_ascii=False),
                    countdown_s,
                    int(generation),
                    now_iso,
                    expires_at,
                ),
            )
            self._conn.commit()
            return self.get_confirm(confirm_id)  # type: ignore[return-value]

    def get_confirm(self, confirm_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM confirms WHERE confirm_id = ?", (confirm_id,)).fetchone()
            return self._row_to_confirm(row)

    def list_pending_confirms(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE confirms SET status = 'expired', resolved_ts = ? WHERE status = 'pending' AND expires_at < ?",
                (utc_now_iso(), now),
            )
            self._conn.commit()
            rows = self._conn.execute(
                "SELECT * FROM confirms WHERE status = 'pending' ORDER BY created_ts DESC"
            ).fetchall()
            return [self._row_to_confirm(r) for r in rows if r is not None]

    def resolve_confirm(
        self,
        confirm_id: str,
        status: str,
        resolved_by: str,
        *,
        require_unexpired: bool = False,
        expected_generation: int | None = None,
    ) -> dict[str, Any] | None:
        clauses = ["confirm_id = ?", "status = 'pending'"]
        params: list[Any] = [status, utc_now_iso(), resolved_by, confirm_id]
        if require_unexpired:
            clauses.append("expires_at >= ?")
            params.append(time.time())
        if expected_generation is not None:
            clauses.append("(generation = 0 OR generation = ?)")
            params.append(int(expected_generation))
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE confirms SET status = ?, resolved_ts = ?, resolved_by = ? WHERE {' AND '.join(clauses)}",
                params,
            )
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            return self.get_confirm(confirm_id)

    def cancel_all_pending_confirms(self, resolved_by: str) -> list[dict[str, Any]]:
        now_iso = utc_now_iso()
        with self._lock:
            rows = self._conn.execute(
                "SELECT confirm_id FROM confirms WHERE status = 'pending'"
            ).fetchall()
            cids = [str(r["confirm_id"]) for r in rows]
            if cids:
                self._conn.execute(
                    "UPDATE confirms SET status = 'cancelled', resolved_ts = ?, resolved_by = ? WHERE status = 'pending'",
                    (now_iso, resolved_by),
                )
                self._conn.commit()
            return [c for cid in cids if (c := self.get_confirm(cid)) is not None]

    # -- Invites & Devices --------------------------------------------------

    def create_invite(self, invite_code: str, ttl_s: int = 300) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO invites (invite_hash, created_ts, expires_at, used) VALUES (?, ?, ?, 0)",
                (sha256_hex(invite_code), utc_now_iso(), time.time() + ttl_s),
            )
            self._conn.commit()

    def consume_invite(self, invite_code: str) -> bool:
        h = sha256_hex(invite_code)
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT invite_hash, expires_at, used FROM invites WHERE invite_hash = ?",
                (h,),
            ).fetchone()
            if row is None or int(row["used"]) != 0 or float(row["expires_at"]) < now:
                return False
            self._conn.execute("UPDATE invites SET used = 1 WHERE invite_hash = ?", (h,))
            self._conn.commit()
            return True

    def register_device(self, device_id: str, name: str, raw_token: str) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO devices (device_id, name, token_hash, created_ts, last_seen_ts, revoked)
                VALUES (?, ?, ?, ?, ?, 0)
                """,
                (device_id, name[:80], sha256_hex(raw_token), now, now),
            )
            self._conn.commit()
            return {"device_id": device_id, "name": name[:80], "created_ts": now}

    def authenticate_device(self, raw_token: str) -> dict[str, Any] | None:
        if not raw_token:
            return None
        h = sha256_hex(raw_token)
        with self._lock:
            row = self._conn.execute(
                "SELECT device_id, name, created_ts, last_seen_ts, revoked FROM devices WHERE token_hash = ?",
                (h,),
            ).fetchone()
            if row is None or int(row["revoked"]) != 0:
                return None
            self._conn.execute(
                "UPDATE devices SET last_seen_ts = ? WHERE device_id = ?",
                (utc_now_iso(), row["device_id"]),
            )
            self._conn.commit()
            return dict(row)

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT device_id, name, created_ts, last_seen_ts, revoked FROM devices ORDER BY created_ts DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def list_active_token_hashes(self, limit: int = 32) -> list[str]:
        """Return SHA-256 token hashes of non-revoked paired devices (for HMAC LAN discovery)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT token_hash FROM devices WHERE revoked = 0 ORDER BY last_seen_ts DESC LIMIT ?",
                (max(1, min(int(limit), 64)),),
            ).fetchall()
            return [str(r["token_hash"]) for r in rows if r["token_hash"]]

    def revoke_device(self, device_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("UPDATE devices SET revoked = 1 WHERE device_id = ?", (device_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # -- Audit Log ----------------------------------------------------------

    def audit(
        self,
        *,
        actor: str,
        action: str,
        target: str,
        risk: str = "low",
        outcome: str = "ok",
        source_ip: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO audit_log (ts, actor, action, target, risk, outcome, source_ip, detail_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    actor,
                    action,
                    target[:500],
                    risk,
                    outcome,
                    source_ip,
                    json.dumps(detail or {}, ensure_ascii=False),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["detail"] = json.loads(d.pop("detail_json", "{}"))
                except Exception:
                    d["detail"] = {}
                out.append(d)
            return out
