"""Append-only, metadata-only audit for durable task tool execution."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import sqlite3

from core.sqlite_file_security import prepare_private_sqlite_path

_ZERO_HASH = "0" * 64
_EVENTS = frozenset({
    "task_tool_execution_started",
    "task_tool_execution_completed",
    "task_tool_execution_unknown",
    "task_tool_recovery_resolved",
})
_HEX64 = re.compile(r"^[a-f0-9]{64}$")


class SQLiteTaskToolAuditLog:
    """Durable task/action lifecycle journal; raw arguments and results are forbidden."""

    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS task_tool_audit_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                worker_id_hash TEXT NOT NULL,
                execution_id TEXT NOT NULL,
                action_digest TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                event_type TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_task_tool_audit_task
                ON task_tool_audit_events(task_id,event_id)""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            yield db
        finally:
            db.close()

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @classmethod
    def _hash(cls, fields: dict) -> str:
        return cls._digest(json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False))

    def __call__(self, *, event: str, task_id: str, worker_id: str,
                 execution_id: str, action_digest: str, tool_name: str,
                 error_type: str | None = None,
                 dispatch_status: str | None = None,
                 resolution: str | None = None,
                 reason: str | None = None,
                 expected_last_event_id: int | None = None) -> int:
        if event not in _EVENTS:
            raise ValueError("unsupported_task_tool_audit_event")
        for name, value, limit in (
            ("task_id", task_id, 128), ("worker_id", worker_id, 200),
            ("tool_name", tool_name, 128),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError("invalid_" + name)
        if not isinstance(execution_id, str) or not _HEX64.fullmatch(execution_id):
            raise ValueError("invalid_execution_id")
        if not isinstance(action_digest, str) or not _HEX64.fullmatch(action_digest):
            raise ValueError("invalid_action_digest")
        metadata = {}
        if error_type is not None:
            if not isinstance(error_type, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,80}", error_type):
                raise ValueError("invalid_error_type")
            metadata["error_type"] = error_type
        if dispatch_status is not None:
            if not isinstance(dispatch_status, str) or dispatch_status not in {
                "completed", "denied", "failed", "invalid", "not_found",
                "idempotency_key_required", "ledger_conflict", "empty",
            }:
                raise ValueError("invalid_dispatch_status")
            metadata["dispatch_status"] = dispatch_status
        if event == "task_tool_recovery_resolved":
            if resolution not in {"executed", "not_executed", "unresolved"}:
                raise ValueError("invalid_recovery_resolution")
            if not isinstance(reason, str) or len(reason.strip()) < 12 or len(reason) > 2000:
                raise ValueError("recovery_reason_required")
            metadata["resolution"] = resolution
            metadata["reason_hash"] = self._digest(reason.strip())
            if type(expected_last_event_id) is not int or expected_last_event_id < 0:
                raise ValueError("expected_last_event_id_required")
        elif resolution is not None or reason is not None or expected_last_event_id is not None:
            raise ValueError("resolution_fields_require_recovery_event")
        created_at = datetime.now(timezone.utc).isoformat()
        worker_hash = self._digest(worker_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if not self._verify_chain_db(db):
                    raise ValueError("task_tool_audit_integrity_check_failed")
                if event == "task_tool_recovery_resolved":
                    latest = db.execute(
                        "SELECT event_id FROM task_tool_audit_events WHERE task_id=? AND execution_id=? ORDER BY event_id DESC LIMIT 1",
                        (task_id, execution_id),
                    ).fetchone()
                    if (
                        (expected_last_event_id == 0 and latest is not None)
                        or (expected_last_event_id > 0 and (
                            latest is None or latest[0] != expected_last_event_id
                        ))
                    ):
                        raise ValueError("recovery_candidate_stale")
                previous = db.execute(
                    "SELECT event_hash FROM task_tool_audit_events ORDER BY event_id DESC LIMIT 1"
                ).fetchone()
                previous_hash = previous[0] if previous else _ZERO_HASH
                fields = {
                    "task_id": task_id, "worker_id_hash": worker_hash,
                    "execution_id": execution_id, "action_digest": action_digest,
                    "tool_name": tool_name, "event_type": event,
                    "metadata": metadata, "created_at": created_at,
                    "previous_hash": previous_hash,
                }
                event_hash = self._hash(fields)
                cursor = db.execute("""INSERT INTO task_tool_audit_events
                    (task_id,worker_id_hash,execution_id,action_digest,tool_name,event_type,
                     metadata_json,created_at,previous_hash,event_hash)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""", (
                        task_id, worker_hash, execution_id, action_digest, tool_name,
                        event, json.dumps(metadata, sort_keys=True, separators=(",", ":")),
                        created_at, previous_hash, event_hash,
                    ))
                db.execute("COMMIT")
                return int(cursor.lastrowid)
            except Exception:
                db.execute("ROLLBACK")
                raise

    def list_events(self, *, task_id: str | None = None, limit: int = 1000) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError("limit must be between 1 and 10000")
        with self._connect() as db:
            if task_id is None:
                rows = db.execute("""SELECT event_id,task_id,worker_id_hash,execution_id,
                    action_digest,tool_name,event_type,metadata_json,created_at,previous_hash,event_hash
                    FROM task_tool_audit_events ORDER BY event_id DESC LIMIT ?""", (limit,)).fetchall()
            else:
                if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128:
                    raise ValueError("invalid_task_id")
                rows = db.execute("""SELECT event_id,task_id,worker_id_hash,execution_id,
                    action_digest,tool_name,event_type,metadata_json,created_at,previous_hash,event_hash
                    FROM task_tool_audit_events WHERE task_id=? ORDER BY event_id DESC LIMIT ?""",
                    (task_id, limit)).fetchall()
        keys = ("event_id","task_id","worker_id_hash","execution_id","action_digest",
                "tool_name","event_type","metadata_json","created_at","previous_hash","event_hash")
        result = []
        for row in rows:
            item = dict(zip(keys, row))
            item["metadata"] = json.loads(item.pop("metadata_json"))
            result.append(item)
        return result

    @classmethod
    def _verify_chain_db(cls, db: sqlite3.Connection) -> bool:
        """Verify the complete journal using the caller's transaction snapshot."""
        rows = db.execute("""SELECT task_id,worker_id_hash,execution_id,action_digest,
            tool_name,event_type,metadata_json,created_at,previous_hash,event_hash
            FROM task_tool_audit_events ORDER BY event_id ASC""").fetchall()
        previous_hash = _ZERO_HASH
        for (task_id, worker_hash, execution_id, digest, tool_name, event, metadata_json,
             created_at, stored_previous, stored_hash) in rows:
            if not isinstance(stored_previous, str) or not hmac.compare_digest(stored_previous, previous_hash):
                return False
            try:
                metadata = json.loads(metadata_json)
            except (TypeError, ValueError):
                return False
            fields = {
                "task_id": task_id, "worker_id_hash": worker_hash,
                "execution_id": execution_id, "action_digest": digest,
                "tool_name": tool_name, "event_type": event,
                "metadata": metadata, "created_at": created_at,
                "previous_hash": stored_previous,
            }
            expected = cls._hash(fields)
            if not isinstance(stored_hash, str) or not hmac.compare_digest(expected, stored_hash):
                return False
            previous_hash = stored_hash
        return True

    def verify_chain(self) -> bool:
        with self._connect() as db:
            db.execute("BEGIN")
            try:
                valid = self._verify_chain_db(db)
                db.execute("COMMIT")
                return valid
            except Exception:
                db.execute("ROLLBACK")
                raise
