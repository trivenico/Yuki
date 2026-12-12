"""SQLite-backed durable state for bounded agent task executions.

The store records lifecycle metadata and validated JSON results. It does not
serialize handlers, approvals, or executable plans for automatic replay.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from itertools import islice
from typing import Iterable


class AgentTaskStore:
    """Small transactional task journal suitable for a single-host MVP."""

    _STATUSES = {"pending", "running", "completed", "failed", "denied", "cancelled", "blocked", "unavailable"}
    _TRANSITIONS = {
        "pending": {"running", "failed", "denied", "cancelled", "blocked", "unavailable"},
        "running": {"completed", "failed", "cancelled"},
    }

    def __init__(self, database: str | Path, *, busy_timeout_ms: int = 5000) -> None:
        if not isinstance(busy_timeout_ms, int) or isinstance(busy_timeout_ms, bool) or not 1 <= busy_timeout_ms <= 30000:
            raise ValueError("busy_timeout_ms must be between 1 and 30000.")
        self._database = str(database)
        self._busy_timeout_ms = busy_timeout_ms
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._database, timeout=self._busy_timeout_ms / 1000)
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
        return connection

    def _initialize(self) -> None:
        with self._connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_task_executions (
                    execution_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    agent TEXT,
                    status TEXT NOT NULL CHECK(status IN
                        ('pending','running','completed','failed','denied','cancelled','blocked','unavailable')),
                    result_json TEXT,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (execution_id, task_id)
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_agent_task_execution_status ON agent_task_executions(status)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_task_events (
                    event_id TEXT PRIMARY KEY, execution_id TEXT NOT NULL, task_id TEXT,
                    event TEXT NOT NULL, status TEXT, actor TEXT, details TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_agent_task_events_execution ON agent_task_events(execution_id, created_at)")

    @staticmethod
    def _validate_id(value: str, label: str) -> None:
        if not isinstance(value, str) or not value or len(value) > 128 or any(ord(c) < 33 for c in value):
            raise ValueError(f"{label} must be a non-empty bounded identifier.")

    def create_execution(self, execution_id: str, tasks: Iterable[object]) -> bool:
        """Atomically reserve an execution ID; False means it was already used."""
        self._validate_id(execution_id, "execution_id")
        rows = []
        now = time.time()
        try:
            bounded_tasks = tuple(islice(iter(tasks), 11))
        except TypeError as exc:
            raise ValueError("tasks must be iterable.") from exc
        if len(bounded_tasks) > 10:
            raise ValueError("An execution must contain at most 10 tasks.")
        for task in bounded_tasks:
            task_id = getattr(task, "task_id", None)
            self._validate_id(task_id, "task_id")
            rows.append((execution_id, task_id, None, "pending", None, "", now, now))
        if not rows or len(rows) > 10 or len({row[1] for row in rows}) != len(rows):
            raise ValueError("An execution must contain 1-10 unique tasks.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT 1 FROM agent_task_executions WHERE execution_id = ? LIMIT 1",
                (execution_id,),
            ).fetchone()
            if existing:
                existing_ids = {
                    row["task_id"] for row in db.execute(
                        "SELECT task_id FROM agent_task_executions WHERE execution_id = ?",
                        (execution_id,),
                    ).fetchall()
                }
                if existing_ids != {row[1] for row in rows}:
                    raise ValueError("execution_id is already bound to a different task set.")
                return False
            db.executemany("""
                INSERT INTO agent_task_executions
                (execution_id, task_id, agent, status, result_json, reason, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, rows)
            db.execute("""
                INSERT INTO agent_task_events
                (event_id, execution_id, task_id, event, status, actor, details, created_at)
                VALUES (?, ?, NULL, 'execution_created', 'pending', NULL, '', ?)
            """, (str(uuid.uuid4()), execution_id, now))
        return True

    def transition(
        self, execution_id: str, task_id: str, status: str, *,
        agent: str | None = None, result: object = None, reason: str = "",
    ) -> bool:
        self._validate_id(execution_id, "execution_id")
        self._validate_id(task_id, "task_id")
        if not isinstance(status, str) or status not in self._STATUSES or not isinstance(reason, str) or len(reason) > 1000:
            raise ValueError("Invalid task transition data.")
        encoded = None
        if status == "completed":
            try:
                encoded = json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            except (TypeError, ValueError, RecursionError) as exc:
                raise ValueError("Task result must be finite JSON data.") from exc
            if len(encoded.encode("utf-8")) > 64 * 1024:
                raise ValueError("Task result exceeds the durable storage limit.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status FROM agent_task_executions WHERE execution_id=? AND task_id=?",
                (execution_id, task_id),
            ).fetchone()
            if row is None or status not in self._TRANSITIONS.get(row["status"], set()):
                return False
            now = time.time()
            db.execute("""
                UPDATE agent_task_executions
                SET status=?, agent=COALESCE(?, agent), result_json=?, reason=?, updated_at=?
                WHERE execution_id=? AND task_id=?
            """, (status, agent, encoded, reason, now, execution_id, task_id))
            db.execute("""
                INSERT INTO agent_task_events
                (event_id, execution_id, task_id, event, status, actor, details, created_at)
                VALUES (?, ?, ?, 'task_transition', ?, ?, ?, ?)
            """, (str(uuid.uuid4()), execution_id, task_id, status, agent, reason, now))
        return True

    def get_execution(self, execution_id: str) -> tuple[dict[str, object], ...]:
        self._validate_id(execution_id, "execution_id")
        with self._connect() as db:
            rows = db.execute("""
                SELECT execution_id, task_id, agent, status, result_json, reason, created_at, updated_at
                FROM agent_task_executions WHERE execution_id=? ORDER BY created_at, task_id
            """, (execution_id,)).fetchall()
        return tuple({
            "execution_id": row["execution_id"], "task_id": row["task_id"],
            "agent": row["agent"], "status": row["status"],
            "result": json.loads(row["result_json"]) if row["result_json"] is not None else None,
            "reason": row["reason"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        } for row in rows)

    def recover_interrupted(self) -> int:
        """Fail running tasks after restart; never replay potentially side-effecting handlers."""
        now = time.time()
        reason = "Execution interrupted before completion; manual retry required."
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            interrupted = db.execute("""
                SELECT execution_id, task_id, agent FROM agent_task_executions WHERE status='running'
            """).fetchall()
            db.execute("""
                UPDATE agent_task_executions
                SET status='failed', reason=?, updated_at=?
                WHERE status='running'
            """, (reason, now))
            db.executemany("""
                INSERT INTO agent_task_events
                (event_id, execution_id, task_id, event, status, actor, details, created_at)
                VALUES (?, ?, ?, 'restart_recovery', 'failed', ?, ?, ?)
            """, [(str(uuid.uuid4()), row["execution_id"], row["task_id"], row["agent"], reason, now)
                  for row in interrupted])
            return len(interrupted)


    def list_executions(self, *, status: str | None = None, limit: int = 50, offset: int = 0) -> tuple[dict[str, object], ...]:
        """Return paginated execution summaries without result payloads."""
        if status is not None and (not isinstance(status, str) or status not in self._STATUSES):
            raise ValueError("Unknown execution status.")
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise ValueError("limit must be 1-200 and offset must be non-negative.")
        query = """SELECT execution_id, COUNT(*) AS task_count,
            SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed_count,
            SUM(CASE WHEN status IN ('failed','denied','cancelled','blocked','unavailable') THEN 1 ELSE 0 END) AS issue_count,
            MAX(updated_at) AS updated_at FROM agent_task_executions"""
        params: list[object] = []
        if status is not None:
            query += " WHERE status=?"
            params.append(status)
        query += " GROUP BY execution_id ORDER BY updated_at DESC LIMIT ? OFFSET ?"
        params.extend((limit, offset))
        with self._connect() as db:
            rows = db.execute(query, params).fetchall()
        return tuple({"execution_id": r["execution_id"], "task_count": r["task_count"],
                      "completed_count": r["completed_count"], "issue_count": r["issue_count"],
                      "updated_at": r["updated_at"]} for r in rows)

    def list_events(self, execution_id: str, *, limit: int = 100) -> tuple[dict[str, object], ...]:
        """Return append-only lifecycle events for one execution."""
        self._validate_id(execution_id, "execution_id")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500.")
        with self._connect() as db:
            rows = db.execute("""SELECT event_id, execution_id, task_id, event, status, actor, details, created_at
                FROM agent_task_events WHERE execution_id=? ORDER BY created_at, event_id LIMIT ?""",
                (execution_id, limit)).fetchall()
        return tuple(dict(row) for row in rows)

    def prepare_retry(self, source_execution_id: str, new_execution_id: str,
                      task_ids: Iterable[str], *, approved_by: str) -> bool:
        """Create a new pending execution for explicitly approved failed tasks.

        The caller must obtain fresh authorization before calling this method.
        The original run is retained and completed tasks cannot be selected.
        """
        self._validate_id(source_execution_id, "source_execution_id")
        self._validate_id(new_execution_id, "new_execution_id")
        self._validate_id(approved_by, "approved_by")
        selected = tuple(islice(iter(task_ids), 11))
        if not selected or len(selected) > 10 or len(set(selected)) != len(selected):
            raise ValueError("Retry must select 1-10 unique task IDs.")
        for task_id in selected:
            self._validate_id(task_id, "task_id")
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            source = db.execute("SELECT task_id, agent, status FROM agent_task_executions WHERE execution_id=?",
                                (source_execution_id,)).fetchall()
            by_id = {row["task_id"]: row for row in source}
            allowed = {"failed", "cancelled", "denied", "blocked", "unavailable"}
            if any(task_id not in by_id or by_id[task_id]["status"] not in allowed for task_id in selected):
                raise ValueError("Only known, non-completed terminal tasks can be retried.")
            if db.execute("SELECT 1 FROM agent_task_executions WHERE execution_id=? LIMIT 1",
                          (new_execution_id,)).fetchone():
                return False
            db.executemany("""INSERT INTO agent_task_executions
                (execution_id, task_id, agent, status, result_json, reason, created_at, updated_at)
                VALUES (?, ?, ?, 'pending', NULL, '', ?, ?)""",
                [(new_execution_id, task_id, by_id[task_id]["agent"], now, now) for task_id in selected])
            db.execute("""INSERT INTO agent_task_events
                (event_id, execution_id, task_id, event, status, actor, details, created_at)
                VALUES (?, ?, NULL, 'retry_prepared', 'pending', ?, ?, ?)""",
                (str(uuid.uuid4()), new_execution_id, approved_by,
                 "source_execution_id=" + source_execution_id, now))
        return True

    def health_check(self) -> dict[str, object]:
        """Return operational health and fail on SQLite integrity errors."""
        with self._connect() as db:
            integrity = db.execute("PRAGMA quick_check").fetchone()[0]
            counts = db.execute("SELECT status, COUNT(*) AS count FROM agent_task_executions GROUP BY status").fetchall()
            latest = db.execute("SELECT MAX(updated_at) FROM agent_task_executions").fetchone()[0]
        if integrity != "ok":
            raise sqlite3.DatabaseError("Agent task store integrity check failed.")
        return {"healthy": True, "integrity": integrity,
                "status_counts": {row["status"]: row["count"] for row in counts},
                "last_updated_at": latest}
