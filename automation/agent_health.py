"""Private, multi-worker specialist heartbeat registry.

This records worker liveness, not model-provider health or task-level success
metrics. A worker is healthy only while its supervised process refreshes a
heartbeat; stale records are retained for diagnosis and never imply availability.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
import sqlite3
from contextlib import closing
from typing import Iterable

from core.sqlite_file_security import prepare_private_sqlite_path

_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_WORKER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_STATES = frozenset({"running", "degraded", "stopped"})


class AgentHealthStore:
    """Persist one heartbeat per worker/agent pair using private SQLite storage."""

    def __init__(self, database_path: str):
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS specialist_agent_heartbeats (
                    agent_id TEXT NOT NULL,
                    worker_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('running','degraded','stopped')),
                    last_seen_at TEXT NOT NULL,
                    last_error_code TEXT,
                    PRIMARY KEY(agent_id, worker_id)
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_agent_heartbeats_seen ON specialist_agent_heartbeats(agent_id, last_seen_at)")

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def heartbeat(self, *, worker_id: str, agent_ids: Iterable[str],
                  status: str, last_error_code: str | None = None) -> None:
        if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
            raise ValueError("worker_id_invalid")
        if status not in _STATES:
            raise ValueError("worker_status_invalid")
        if last_error_code is not None and (
            not isinstance(last_error_code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", last_error_code)
        ):
            raise ValueError("error_code_invalid")
        if status == "running" and last_error_code is not None:
            raise ValueError("running_worker_cannot_have_error")
        if isinstance(agent_ids, (str, bytes)):
            raise ValueError("agent_ids_invalid")
        ids = tuple(sorted(set(agent_ids)))
        if not 1 <= len(ids) <= 32 or any(not isinstance(value, str) or not _AGENT_ID.fullmatch(value) for value in ids):
            raise ValueError("agent_ids_invalid")
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.executemany("""
                INSERT INTO specialist_agent_heartbeats(
                    agent_id, worker_id, status, last_seen_at, last_error_code
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(agent_id, worker_id) DO UPDATE SET
                    status=excluded.status, last_seen_at=excluded.last_seen_at,
                    last_error_code=excluded.last_error_code
            """, [(agent_id, worker_id, status, now, last_error_code) for agent_id in ids])

    def snapshot(self, *, stale_after_seconds: int = 90) -> tuple[dict, ...]:
        if type(stale_after_seconds) is not int or not 5 <= stale_after_seconds <= 3600:
            raise ValueError("stale_after_seconds_out_of_range")
        with closing(self._connect()) as db, db:
            rows = db.execute("""
                SELECT agent_id, worker_id, status, last_seen_at, last_error_code
                FROM specialist_agent_heartbeats
                ORDER BY agent_id, last_seen_at DESC
            """).fetchall()
        now = datetime.now(timezone.utc)
        by_agent: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            by_agent.setdefault(row["agent_id"], []).append(row)
        result = []
        from datetime import timedelta
        for agent_id, records in sorted(by_agent.items()):
            fresh = []
            for row in records:
                try:
                    seen = datetime.fromisoformat(row["last_seen_at"])
                    if seen.tzinfo is not None and now - seen <= timedelta(seconds=stale_after_seconds):
                        fresh.append(row)
                except (TypeError, ValueError):
                    continue
            if any(row["status"] == "running" for row in fresh):
                status = "healthy"
            elif any(row["status"] == "degraded" for row in fresh):
                status = "degraded"
            else:
                status = "stale"
            latest = records[0]
            result.append({
                "agent_id": agent_id, "status": status,
                "last_seen_at": latest["last_seen_at"],
                "active_workers": sum(row["status"] == "running" for row in fresh),
                "last_error_code": next((row["last_error_code"] for row in fresh if row["last_error_code"]), None),
            })
        return tuple(result)
