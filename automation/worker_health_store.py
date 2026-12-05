"""Owner-scoped, append-only journal for redacted worker lifecycle events.

The journal deliberately excludes task identifiers, prompts, arguments, results,
provider errors, credentials and arbitrary caller-supplied metadata. Inspection
is cursor-based and bounded; physical archival/retention is a separate policy
because deleting rows would violate this journal's append-only guarantee.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import sqlite3
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_EVENT_KINDS = frozenset({
    "worker_configured", "worker_stopping", "worker_stopped",
    "worker_shutdown_timeout", "lease_heartbeat_lost",
    "lease_recovered", "supervisor_cycle_completed",
})
_METADATA_KEYS = {
    "worker_configured": frozenset({"status"}),
    "worker_stopping": frozenset(),
    "worker_stopped": frozenset(),
    "worker_shutdown_timeout": frozenset({"active_handler_count"}),
    "lease_heartbeat_lost": frozenset({"error_code"}),
    "lease_recovered": frozenset({"recovered_count"}),
    "supervisor_cycle_completed": frozenset({
        "status", "processed_count", "succeeded_count", "failed_count",
        "recovered_count",
    }),
}
_MAX_METADATA_BYTES = 1024
_MAX_PAGE_SIZE = 100


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{field} must be a bounded identifier")
    return value


@dataclass(frozen=True)
class WorkerLifecycleEvent:
    sequence: int
    worker_id: str
    kind: str
    actor_id: str
    occurred_at: str
    metadata: dict[str, Any]


class WorkerHealthEventStore:
    """Persist safe worker lifecycle events in the mission database."""

    def __init__(self, database_path: str) -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty text")
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS worker_lifecycle_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id TEXT NOT NULL,
                    worker_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_worker_lifecycle_owner_sequence
                ON worker_lifecycle_events(owner_id, sequence)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS worker_lifecycle_no_update
                BEFORE UPDATE ON worker_lifecycle_events
                BEGIN SELECT RAISE(ABORT, 'worker lifecycle events are append-only'); END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS worker_lifecycle_no_delete
                BEFORE DELETE ON worker_lifecycle_events
                BEGIN SELECT RAISE(ABORT, 'worker lifecycle events are append-only'); END
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            yield_db = db
            try:
                yield yield_db
                db.commit()
            except Exception:
                db.rollback()
                raise
        finally:
            db.close()

    @staticmethod
    def _metadata(kind: str, metadata: dict[str, Any] | None) -> str:
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict) or set(metadata) - _METADATA_KEYS[kind]:
            raise ValueError("metadata contains unsupported fields")
        for key, value in metadata.items():
            if key in {"status", "error_code"}:
                if not isinstance(value, str) or len(value) > 64 or not re.fullmatch(r"[a-z_]{1,64}", value):
                    raise ValueError("metadata contains an invalid code")
            elif type(value) is not int or value < 0 or value > 100000:
                raise ValueError("metadata counts must be bounded non-negative integers")
        encoded = json.dumps(metadata, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode("utf-8")) > _MAX_METADATA_BYTES:
            raise ValueError("metadata exceeds the size limit")
        return encoded

    def append(
        self, *, owner_id: str, worker_id: str, kind: str, actor_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> WorkerLifecycleEvent:
        owner = _identifier(owner_id, "owner_id")
        worker = _identifier(worker_id, "worker_id")
        actor = _identifier(actor_id, "actor_id")
        if kind not in _EVENT_KINDS:
            raise ValueError("unsupported worker lifecycle event")
        encoded = self._metadata(kind, metadata)
        occurred_at = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""
                INSERT INTO worker_lifecycle_events
                    (owner_id, worker_id, kind, actor_id, occurred_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (owner, worker, kind, actor, occurred_at, encoded))
            sequence = int(cursor.lastrowid)
        return WorkerLifecycleEvent(sequence, worker, kind, actor, occurred_at, json.loads(encoded))

    def list_for_owner(
        self, *, owner_id: str, after_sequence: int = 0, limit: int = 50,
    ) -> tuple[WorkerLifecycleEvent, ...]:
        owner = _identifier(owner_id, "owner_id")
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence must be a non-negative integer")
        if type(limit) is not int or not 1 <= limit <= _MAX_PAGE_SIZE:
            raise ValueError("limit must be an integer from 1 to 100")
        with self._connect() as db:
            rows = db.execute("""
                SELECT sequence, worker_id, kind, actor_id, occurred_at, metadata_json
                FROM worker_lifecycle_events
                WHERE owner_id=? AND sequence>?
                ORDER BY sequence LIMIT ?
            """, (owner, after_sequence, limit)).fetchall()
        return tuple(WorkerLifecycleEvent(
            sequence=row["sequence"], worker_id=row["worker_id"],
            kind=row["kind"], actor_id=row["actor_id"],
            occurred_at=row["occurred_at"], metadata=json.loads(row["metadata_json"]),
        ) for row in rows)
