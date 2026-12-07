"""Persistent recurring-job definitions and idempotent due-occurrence claims.

The store schedules work but never executes workflows. Consumers should use each
occurrence's stable idempotency_key when creating a run in WorkflowRunStore.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
import json
import hashlib
import hmac
from pathlib import Path
import secrets
import sqlite3
from typing import Any

from automation.recurrence import RecurrenceRule
from core.sqlite_file_security import prepare_private_sqlite_path


class RecurringJobError(RuntimeError):
    """Base error for recurring-job persistence."""


class RecurringJobConflict(RecurringJobError):
    """Raised when a version changed or an idempotency key conflicts."""


@dataclass(frozen=True)
class RecurringJob:
    job_id: str
    owner_id: str
    name: str
    rule: RecurrenceRule
    workflow_definition: list[dict[str, Any]]
    enabled: bool
    next_run_at: str | None
    created_at: str
    updated_at: str
    version: int


@dataclass(frozen=True)
class DueOccurrence:
    occurrence_id: str
    job_id: str
    scheduled_for: str
    idempotency_key: str
    state: str
    claimed_by: str | None
    lease_expires_at: str | None
    created_at: str


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(field + " must be a timezone-aware datetime.")
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _rule_json(rule: RecurrenceRule) -> str:
    return json.dumps({
        "frequency": rule.frequency,
        "start_date": rule.start_date.isoformat(),
        "local_time": rule.local_time.isoformat(),
        "timezone_name": rule.timezone_name,
        "interval": rule.interval,
        "weekdays": list(rule.weekdays),
        "day_of_month": rule.day_of_month,
    }, sort_keys=True, separators=(",", ":"))


def _rule_from_json(raw: str) -> RecurrenceRule:
    data = json.loads(raw)
    return RecurrenceRule(
        frequency=data["frequency"],
        start_date=date.fromisoformat(data["start_date"]),
        local_time=time.fromisoformat(data["local_time"]),
        timezone_name=data["timezone_name"],
        interval=data["interval"],
        weekdays=tuple(data["weekdays"]),
        day_of_month=data["day_of_month"],
    )


class RecurringJobStore:
    """SQLite-backed schedule registry and deduplicated occurrence creator.

    Each due occurrence has a database-enforced unique (job_id, scheduled_for)
    identity and a stable workflow idempotency key. Expired claims may be
    reclaimed, but the occurrence identity never changes. Claimed work is in-flight and survives cancellation.
    """

    def __init__(self, database_path: str | Path):
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS recurring_jobs (
                    job_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL DEFAULT 'system',
                    name TEXT NOT NULL,
                    rule_json TEXT NOT NULL,
                    workflow_definition_json TEXT NOT NULL,
                    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
                    next_run_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(recurring_jobs)")}
            if "owner_id" not in columns:
                db.execute("ALTER TABLE recurring_jobs ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'system'")
            db.execute("CREATE INDEX IF NOT EXISTS idx_recurring_jobs_owner_created ON recurring_jobs(owner_id, created_at)")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_recurring_jobs_due
                ON recurring_jobs(enabled, next_run_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recurring_occurrences (
                    occurrence_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES recurring_jobs(job_id),
                    scheduled_for TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL CHECK(state IN ('pending', 'claimed', 'dispatched', 'cancelled')),
                    claimed_by TEXT,
                    lease_expires_at TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(job_id, scheduled_for)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recurring_audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_hash TEXT NOT NULL, job_hash TEXT NOT NULL,
                    event_type TEXT NOT NULL, actor_hash TEXT NOT NULL,
                    occurred_at TEXT NOT NULL, metadata_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_recurring_audit_owner_event ON recurring_audit_events(owner_hash, event_id)")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_recurring_occurrences_claim
                ON recurring_occurrences(state, lease_expires_at, created_at)
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return _Connection(db)

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100 or "\x00" in name:
            raise ValueError("name must be non-empty text of at most 100 characters.")
        return name.strip()

    @staticmethod
    def _validate_definition(definition: Any) -> list[dict[str, Any]]:
        if not isinstance(definition, (list, tuple)) or not 1 <= len(definition) <= 20:
            raise ValueError("workflow_definition must contain 1-20 steps.")
        from automation.workflow_engine import WorkflowEngine
        steps = WorkflowEngine._validate_step
        validated = [steps(i, step) for i, step in enumerate(definition)]
        names = [step[0] for step in validated]
        if len(names) != len(set(names)):
            raise ValueError("workflow step names must be unique.")
        result = [
            {"name": n, "action": a, "argument": arg, "requires_approval": approval}
            for n, a, arg, approval in validated
        ]
        encoded = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 32 * 1024:
            raise ValueError("workflow_definition exceeds the 32768-byte limit.")
        return result

    @staticmethod
    def _job(row: sqlite3.Row) -> RecurringJob:
        return RecurringJob(
            job_id=row["job_id"], owner_id=row["owner_id"], name=row["name"], rule=_rule_from_json(row["rule_json"]),
            workflow_definition=json.loads(row["workflow_definition_json"]),
            enabled=bool(row["enabled"]), next_run_at=row["next_run_at"],
            created_at=row["created_at"], updated_at=row["updated_at"], version=row["version"],
        )

    @staticmethod
    def _occurrence(row: sqlite3.Row) -> DueOccurrence:
        return DueOccurrence(
            occurrence_id=row["occurrence_id"], job_id=row["job_id"],
            scheduled_for=row["scheduled_for"], idempotency_key=row["idempotency_key"],
            state=row["state"], claimed_by=row["claimed_by"],
            lease_expires_at=row["lease_expires_at"], created_at=row["created_at"],
        )

    @staticmethod
    def _audit_digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @classmethod
    def _append_audit(cls, db, *, owner_id: str, job_id: str,
                      event_type: str, metadata: dict[str, Any],
                      occurred_at: str) -> int:
        if event_type not in {"created", "paused", "resumed", "cancelled", "dispatched"}:
            raise ValueError("unsupported recurring audit event")
        owner_hash, job_hash = cls._audit_digest(owner_id), cls._audit_digest(job_id)
        metadata_json = json.dumps(metadata, sort_keys=True, separators=(",", ":"))
        previous = db.execute("SELECT event_hash FROM recurring_audit_events ORDER BY event_id DESC LIMIT 1").fetchone()
        previous_hash = previous["event_hash"] if previous else "0" * 64
        payload = {"owner_hash": owner_hash, "job_hash": job_hash,
                   "event_type": event_type, "actor_hash": owner_hash,
                   "occurred_at": occurred_at, "metadata_json": metadata_json,
                   "previous_hash": previous_hash}
        event_hash = cls._audit_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))
        cursor = db.execute("""INSERT INTO recurring_audit_events
            (owner_hash,job_hash,event_type,actor_hash,occurred_at,metadata_json,previous_hash,event_hash)
            VALUES (?,?,?,?,?,?,?,?)""",
            (owner_hash, job_hash, event_type, owner_hash, occurred_at,
             metadata_json, previous_hash, event_hash))
        return int(cursor.lastrowid)

    def list_audit_events(self, job_id: str, *, owner_id: str, limit: int = 100) -> list[dict[str, Any]]:
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("owner_id must be non-empty text.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connect() as db:
            rows = db.execute("""SELECT event_id,event_type,occurred_at,metadata_json,event_hash
                FROM recurring_audit_events WHERE owner_hash=? AND job_hash=?
                ORDER BY event_id DESC LIMIT ?""",
                (self._audit_digest(owner_id), self._audit_digest(job_id), limit)).fetchall()
        return [{"event_id": row["event_id"], "event_type": row["event_type"],
                 "occurred_at": row["occurred_at"], "metadata": json.loads(row["metadata_json"]),
                 "event_hash": row["event_hash"]} for row in rows]

    def verify_audit_chain(self) -> bool:
        with self._connect() as db:
            rows = db.execute("""SELECT owner_hash,job_hash,event_type,actor_hash,occurred_at,
                metadata_json,previous_hash,event_hash FROM recurring_audit_events ORDER BY event_id""").fetchall()
        previous_hash = "0" * 64
        for row in rows:
            if not hmac.compare_digest(row["previous_hash"], previous_hash):
                return False
            payload = {"owner_hash": row["owner_hash"], "job_hash": row["job_hash"],
                       "event_type": row["event_type"], "actor_hash": row["actor_hash"],
                       "occurred_at": row["occurred_at"], "metadata_json": row["metadata_json"],
                       "previous_hash": row["previous_hash"]}
            expected = self._audit_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))
            if not hmac.compare_digest(expected, row["event_hash"]):
                return False
            previous_hash = row["event_hash"]
        return True

    def create(
        self, *, name: str, rule: RecurrenceRule,
        workflow_definition: list[dict[str, Any]], now: datetime | None = None,
        owner_id: str = "system",
    ) -> RecurringJob:
        if not isinstance(rule, RecurrenceRule):
            raise ValueError("rule must be a RecurrenceRule.")
        current = _utc(now or datetime.now(timezone.utc), "now")
        name = self._validate_name(name)
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
            raise ValueError("owner_id must be non-empty bounded text.")
        owner_id = owner_id.strip()
        definition = self._validate_definition(workflow_definition)
        encoded_definition = json.dumps(definition, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        next_run = rule.next_after(current)
        timestamp = _iso(current)
        job_id = secrets.token_urlsafe(18)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO recurring_jobs (
                    job_id, owner_id, name, rule_json, workflow_definition_json, enabled,
                    next_run_at, created_at, updated_at, version
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, 0)
            """, (job_id, owner_id, name, _rule_json(rule), encoded_definition, _iso(next_run), timestamp, timestamp))
            self._append_audit(db, owner_id=owner_id, job_id=job_id, event_type="created", metadata={"version": 0}, occurred_at=timestamp)
            return self._job(db.execute(
                "SELECT * FROM recurring_jobs WHERE job_id=?", (job_id,)
            ).fetchone())

    def get(self, job_id: str, *, owner_id: str | None = None) -> RecurringJob | None:
        if not isinstance(job_id, str) or not job_id:
            raise ValueError("job_id must be non-empty text.")
        with self._connect() as db:
            if owner_id is None:
                row = db.execute("SELECT * FROM recurring_jobs WHERE job_id=?", (job_id,)).fetchone()
            else:
                row = db.execute("SELECT * FROM recurring_jobs WHERE job_id=? AND owner_id=?", (job_id, owner_id)).fetchone()
            return self._job(row) if row else None

    def list_jobs(self, *, enabled: bool | None = None, limit: int = 100, owner_id: str | None = None) -> list[RecurringJob]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if enabled is not None and type(enabled) is not bool:
            raise ValueError("enabled must be a boolean or None.")
        with self._connect() as db:
            clauses, values = [], []
            if owner_id is not None:
                clauses.append("owner_id=?")
                values.append(owner_id)
            if enabled is not None:
                clauses.append("enabled=?")
                values.append(int(enabled))
            where = " WHERE " + " AND ".join(clauses) if clauses else ""
            rows = db.execute(
                "SELECT * FROM recurring_jobs" + where + " ORDER BY created_at DESC LIMIT ?",
                (*values, limit),
            ).fetchall()
            return [self._job(row) for row in rows]

    def _set_enabled(
        self, job_id: str, *, enabled: bool, expected_version: int, now: datetime | None,
        owner_id: str | None = None,
    ) -> RecurringJob:
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        current = _utc(now or datetime.now(timezone.utc), "now")
        timestamp = _iso(current)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if owner_id is None:
                row = db.execute("SELECT * FROM recurring_jobs WHERE job_id=?", (job_id,)).fetchone()
            else:
                row = db.execute("SELECT * FROM recurring_jobs WHERE job_id=? AND owner_id=?", (job_id, owner_id)).fetchone()
            if row is None:
                raise KeyError("recurring job not found.")
            if row["version"] != expected_version:
                raise RecurringJobConflict("recurring job version changed; reload before updating.")
            next_run = row["next_run_at"]
            if enabled and not row["enabled"]:
                next_run = _iso(_rule_from_json(row["rule_json"]).next_after(current))
            db.execute("""
                UPDATE recurring_jobs SET enabled=?, next_run_at=?, updated_at=?, version=version+1
                WHERE job_id=? AND version=?
            """, (int(enabled), next_run, timestamp, job_id, expected_version))
            self._append_audit(db, owner_id=row["owner_id"], job_id=job_id,
                               event_type="resumed" if enabled else "paused",
                               metadata={"version": expected_version + 1}, occurred_at=timestamp)
            return self._job(db.execute(
                "SELECT * FROM recurring_jobs WHERE job_id=?", (job_id,)
            ).fetchone())

    def pause(self, job_id: str, *, expected_version: int, now: datetime | None = None, owner_id: str | None = None) -> RecurringJob:
        return self._set_enabled(job_id, enabled=False, expected_version=expected_version, now=now, owner_id=owner_id)

    def resume(self, job_id: str, *, expected_version: int, now: datetime | None = None, owner_id: str | None = None) -> RecurringJob:
        return self._set_enabled(job_id, enabled=True, expected_version=expected_version, now=now, owner_id=owner_id)

    def cancel(self, job_id: str, *, expected_version: int, now: datetime | None = None, owner_id: str | None = None) -> RecurringJob:
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        current = _utc(now or datetime.now(timezone.utc), "now")
        timestamp = _iso(current)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if owner_id is None:
                row = db.execute("SELECT * FROM recurring_jobs WHERE job_id=?", (job_id,)).fetchone()
            else:
                row = db.execute("SELECT * FROM recurring_jobs WHERE job_id=? AND owner_id=?", (job_id, owner_id)).fetchone()
            if row is None:
                raise KeyError("recurring job not found.")
            if row["version"] != expected_version:
                raise RecurringJobConflict("recurring job version changed; reload before cancelling.")
            db.execute(
                "UPDATE recurring_jobs SET enabled=0, updated_at=?, version=version+1 WHERE job_id=? AND version=?",
                (timestamp, job_id, expected_version),
            )
            db.execute(
                "UPDATE recurring_occurrences SET state='cancelled', claimed_by=NULL, lease_expires_at=NULL "
                "WHERE job_id=? AND state='pending'", (job_id,),
            )
            self._append_audit(db, owner_id=row["owner_id"], job_id=job_id,
                               event_type="cancelled", metadata={"version": expected_version + 1},
                               occurred_at=timestamp)
            return self._job(db.execute(
                "SELECT * FROM recurring_jobs WHERE job_id=?", (job_id,)
            ).fetchone())

    def claim_due(
        self, *, worker_id: str, now: datetime | None = None,
        lease_seconds: int = 60, limit: int = 25,
    ) -> list[DueOccurrence]:
        """Create due occurrences and lease pending ones atomically; never execute them."""
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        current = _utc(now or datetime.now(timezone.utc), "now")
        timestamp = _iso(current)
        lease_until = _iso(current + timedelta(seconds=lease_seconds))
        claimed: list[DueOccurrence] = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Recover expired occurrence leases without changing occurrence identity.
            db.execute("""
                UPDATE recurring_occurrences
                SET state=CASE
                    WHEN EXISTS (
                        SELECT 1 FROM recurring_jobs
                        WHERE recurring_jobs.job_id=recurring_occurrences.job_id
                          AND recurring_jobs.enabled=1
                    ) THEN 'pending'
                    ELSE 'cancelled'
                END,
                claimed_by=NULL, lease_expires_at=NULL
                WHERE state='claimed' AND lease_expires_at<=?
            """, (timestamp,))
            due_jobs = db.execute("""
                SELECT * FROM recurring_jobs WHERE enabled=1 AND next_run_at<=?
                ORDER BY next_run_at, job_id LIMIT ?
            """, (timestamp, limit)).fetchall()
            created_count = 0
            for job in due_jobs:
                rule = _rule_from_json(job["rule_json"])
                scheduled_dt = datetime.fromisoformat(job["next_run_at"])
                # Catch up a single job across missed intervals, but cap the
                # total number of new occurrences per poll to prevent a burst.
                while scheduled_dt <= current and created_count < limit:
                    scheduled = _iso(scheduled_dt)
                    occurrence_id = secrets.token_urlsafe(18)
                    idem = "recurring:" + job["job_id"] + ":" + scheduled
                    inserted = db.execute("""
                        INSERT OR IGNORE INTO recurring_occurrences (
                            occurrence_id, job_id, scheduled_for, idempotency_key,
                            state, created_at
                        ) VALUES (?, ?, ?, ?, 'pending', ?)
                    """, (occurrence_id, job["job_id"], scheduled, idem, timestamp))
                    if inserted.rowcount:
                        created_count += 1
                    scheduled_dt = rule.next_after(scheduled_dt)
                db.execute("""
                    UPDATE recurring_jobs SET next_run_at=?, updated_at=?, version=version+1
                    WHERE job_id=? AND version=?
                """, (_iso(scheduled_dt), timestamp, job["job_id"], job["version"]))
                if created_count >= limit:
                    break
            rows = db.execute("""
                SELECT * FROM recurring_occurrences WHERE state='pending'
                ORDER BY scheduled_for, job_id LIMIT ?
            """, (limit,)).fetchall()
            for row in rows:
                changed = db.execute("""
                    UPDATE recurring_occurrences SET state='claimed', claimed_by=?, lease_expires_at=?
                    WHERE occurrence_id=? AND state='pending'
                """, (worker_id.strip(), lease_until, row["occurrence_id"]))
                if changed.rowcount:
                    fresh = db.execute(
                        "SELECT * FROM recurring_occurrences WHERE occurrence_id=?",
                        (row["occurrence_id"],),
                    ).fetchone()
                    claimed.append(self._occurrence(fresh))
        return claimed

    def mark_dispatched(
        self, occurrence_id: str, *, worker_id: str, now: datetime | None = None,
    ) -> DueOccurrence:
        """Mark hand-off only; caller must first idempotently create its workflow run."""
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text.")
        current = _utc(now or datetime.now(timezone.utc), "now")
        timestamp = _iso(current)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM recurring_occurrences WHERE occurrence_id=?", (occurrence_id,)
            ).fetchone()
            if row is None:
                raise KeyError("recurring occurrence not found.")
            if row["state"] != "claimed" or row["claimed_by"] != worker_id:
                raise RecurringJobConflict("occurrence is not leased to this worker.")
            if not row["lease_expires_at"] or row["lease_expires_at"] <= timestamp:
                raise RecurringJobConflict("occurrence lease expired.")
            db.execute("""
                UPDATE recurring_occurrences SET state='dispatched', claimed_by=NULL, lease_expires_at=NULL
                WHERE occurrence_id=? AND state='claimed' AND claimed_by=?
            """, (occurrence_id, worker_id))
            job = db.execute("SELECT owner_id FROM recurring_jobs WHERE job_id=?", (row["job_id"],)).fetchone()
            self._append_audit(db, owner_id=job["owner_id"], job_id=row["job_id"],
                               event_type="dispatched",
                               metadata={"occurrence_id_hash": self._audit_digest(occurrence_id)},
                               occurred_at=timestamp)
            return self._occurrence(db.execute(
                "SELECT * FROM recurring_occurrences WHERE occurrence_id=?", (occurrence_id,)
            ).fetchone())

    def list_occurrences(self, job_id: str, *, limit: int = 100, owner_id: str | None = None) -> list[DueOccurrence]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connect() as db:
            if owner_id is None:
                rows = db.execute("""
                    SELECT * FROM recurring_occurrences WHERE job_id=?
                    ORDER BY scheduled_for DESC LIMIT ?
                """, (job_id, limit)).fetchall()
            else:
                rows = db.execute("""
                    SELECT o.* FROM recurring_occurrences o
                    JOIN recurring_jobs j ON j.job_id=o.job_id
                    WHERE o.job_id=? AND j.owner_id=?
                    ORDER BY o.scheduled_for DESC LIMIT ?
                """, (job_id, owner_id, limit)).fetchall()
            return [self._occurrence(row) for row in rows]


class _Connection:
    """Small context manager ensuring SQLite transactions commit or roll back and close."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, exc_type, exc, traceback):
        try:
            if exc_type is None:
                self.db.commit()
            else:
                self.db.rollback()
        finally:
            self.db.close()
        return False
