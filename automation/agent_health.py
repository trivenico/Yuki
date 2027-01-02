"""Private, multi-worker specialist heartbeat registry.

This records worker liveness, not model-provider health or task-level success
metrics. A worker is healthy only while its supervised process refreshes a
heartbeat; stale records are retained for diagnosis and never imply availability.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import re
import sqlite3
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
        if not isinstance(status, str) or status not in _STATES:
            raise ValueError("worker_status_invalid")
        if last_error_code is not None and (
            not isinstance(last_error_code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", last_error_code)
        ):
            raise ValueError("error_code_invalid")
        if status == "running" and last_error_code is not None:
            raise ValueError("running_worker_cannot_have_error")
        if isinstance(agent_ids, (str, bytes, dict)):
            raise ValueError("agent_ids_invalid")
        try:
            iterator = iter(agent_ids)
        except TypeError as exc:
            raise ValueError("agent_ids_invalid") from exc
        unique = set()
        for value in iterator:
            if not isinstance(value, str) or not _AGENT_ID.fullmatch(value):
                raise ValueError("agent_ids_invalid")
            unique.add(value)
            if len(unique) > 256:
                raise ValueError("agent_ids_invalid")
        if not unique:
            raise ValueError("agent_ids_invalid")
        ids = tuple(sorted(unique))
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

    def snapshot(
        self, *, stale_after_seconds: int = 90, now: datetime | None = None,
    ) -> tuple[dict, ...]:
        if type(stale_after_seconds) is not int or not 5 <= stale_after_seconds <= 3600:
            raise ValueError("stale_after_seconds_out_of_range")
        current_time = now or datetime.now(timezone.utc)
        if (
            not isinstance(current_time, datetime)
            or current_time.tzinfo is None
            or current_time.utcoffset() is None
        ):
            raise ValueError("snapshot_time_must_be_timezone_aware")
        current_time = current_time.astimezone(timezone.utc)
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT agent_id, worker_id, status, last_seen_at, last_error_code
                FROM specialist_agent_heartbeats
                ORDER BY agent_id, last_seen_at DESC
            """).fetchall()
        by_agent: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            by_agent.setdefault(row["agent_id"], []).append(row)
        result = []
        for agent_id, records in sorted(by_agent.items()):
            fresh = []
            for row in records:
                try:
                    seen = datetime.fromisoformat(row["last_seen_at"])
                    age = current_time - seen.astimezone(timezone.utc) if seen.tzinfo is not None else None
                    if age is not None and timedelta(0) <= age <= timedelta(seconds=stale_after_seconds):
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

    def snapshot_workers(
        self, *, stale_after_seconds: int = 90, now: datetime | None = None,
        limit: int = 100,
    ) -> tuple[dict, ...]:
        """Return one bounded, redacted lifecycle observation per worker.

        The newest agent heartbeat represents the worker's latest published
        lifecycle state. Ties are deterministic. Future, malformed, and expired
        timestamps are stale. Agent IDs and raw error codes never leave this
        projection.
        """
        if type(stale_after_seconds) is not int or not 5 <= stale_after_seconds <= 3600:
            raise ValueError("stale_after_seconds_out_of_range")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("worker_snapshot_limit_out_of_range")
        current_time = now or datetime.now(timezone.utc)
        if (
            not isinstance(current_time, datetime)
            or current_time.tzinfo is None
            or current_time.utcoffset() is None
        ):
            raise ValueError("snapshot_time_must_be_timezone_aware")
        current_time = current_time.astimezone(timezone.utc)
        with closing(self._connect()) as db:
            rows = db.execute(
                """
                SELECT worker_id, status, last_seen_at
                FROM (
                    SELECT worker_id, status, last_seen_at, agent_id,
                           ROW_NUMBER() OVER (
                               PARTITION BY worker_id
                               ORDER BY last_seen_at DESC, agent_id ASC
                           ) AS row_number
                    FROM specialist_agent_heartbeats
                )
                WHERE row_number = 1
                ORDER BY worker_id
                LIMIT ?
                """,
                (limit + 1,),
            ).fetchall()
        if len(rows) > limit:
            raise ValueError("worker_snapshot_exceeds_limit")
        result = []
        for row in rows:
            status = "stale"
            try:
                seen = datetime.fromisoformat(row["last_seen_at"])
                if seen.tzinfo is not None:
                    age = current_time - seen.astimezone(timezone.utc)
                    if timedelta(0) <= age <= timedelta(seconds=stale_after_seconds):
                        status = {
                            "running": "active",
                            "degraded": "degraded",
                            "stopped": "stopped",
                        }[row["status"]]
            except (TypeError, ValueError, KeyError):
                pass
            result.append({
                "worker_id": row["worker_id"],
                "status": status,
                "last_seen_at": row["last_seen_at"],
            })
        return tuple(result)
