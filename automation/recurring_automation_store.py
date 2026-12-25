"""Owner-scoped durable recurrence definitions and occurrence outbox.

This store materializes due occurrences only. A host-owned dispatcher must
publish pending occurrences to the workflow queue using occurrence_id as its
idempotency key; this module never executes automation handlers.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import secrets
import sqlite3
from typing import Iterator

from automation.recurrence import RecurrenceRule
from core.owner_erasure_fence import OwnerErasureFence
from core.sqlite_file_security import prepare_private_sqlite_path


class RecurringAutomationError(RuntimeError):
    """Base error for recurring automation persistence."""


class RecurringAutomationConflict(RecurringAutomationError):
    """Raised when an idempotency key or optimistic version conflicts."""


@dataclass(frozen=True)
class RecurringSchedule:
    schedule_id: str
    owner_id: str
    name: str
    rule: RecurrenceRule
    enabled: bool
    next_due_at: datetime
    version: int
    workflow_definition: list[dict] | None = None


@dataclass(frozen=True)
class RecurringOccurrence:
    occurrence_id: str
    schedule_id: str
    owner_id: str
    scheduled_for: datetime
    state: str
    created_at: datetime


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field}_must_be_timezone_aware")
    return value.astimezone(timezone.utc)


def _owner(value: str) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > 256
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        raise ValueError("owner_id_invalid")
    return value.strip()


def _rule_json(rule: RecurrenceRule) -> str:
    value = {
        "frequency": rule.frequency,
        "start_date": rule.start_date.isoformat(),
        "local_time": rule.local_time.isoformat(),
        "timezone_name": rule.timezone_name,
        "interval": rule.interval,
        "weekdays": list(rule.weekdays),
        "day_of_month": rule.day_of_month,
    }
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _rule_from_json(value: str) -> RecurrenceRule:
    data = json.loads(value)
    return RecurrenceRule(
        frequency=data["frequency"],
        start_date=date.fromisoformat(data["start_date"]),
        local_time=time.fromisoformat(data["local_time"]),
        timezone_name=data["timezone_name"],
        interval=data["interval"],
        weekdays=tuple(data["weekdays"]),
        day_of_month=data["day_of_month"],
    )


class RecurringAutomationStore:
    """SQLite-backed schedules and a transactional occurrence outbox.

    Owner identity must come from a trusted authenticated host. Every owner
    operation is serialized with the shared erasure fence.
    """

    def __init__(self, database_path: str | Path, *, erasure_fence: OwnerErasureFence):
        if not isinstance(erasure_fence, OwnerErasureFence):
            raise TypeError("erasure_fence_required")
        self.erasure_fence = erasure_fence
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS recurring_schedules (
                    schedule_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    rule_json TEXT NOT NULL,
                    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
                    next_due_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    workflow_definition_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(recurring_schedules)")}
            if "workflow_definition_json" not in columns:
                db.execute("ALTER TABLE recurring_schedules ADD COLUMN workflow_definition_json TEXT")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_recurring_schedules_due
                ON recurring_schedules(owner_id, enabled, next_due_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS recurring_occurrences (
                    occurrence_id TEXT PRIMARY KEY,
                    schedule_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    scheduled_for TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending', 'enqueued')),
                    created_at TEXT NOT NULL,
                    enqueued_at TEXT,
                    UNIQUE(schedule_id, scheduled_for),
                    FOREIGN KEY(schedule_id) REFERENCES recurring_schedules(schedule_id)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_recurring_occurrences_outbox
                ON recurring_occurrences(owner_id, state, created_at)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS recurring_schedule_owner_immutable
                BEFORE UPDATE OF owner_id ON recurring_schedules
                WHEN OLD.owner_id IS NOT NEW.owner_id
                BEGIN
                    SELECT RAISE(ABORT, 'recurring schedule owner is immutable');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS recurring_occurrence_owner_immutable
                BEFORE UPDATE OF owner_id ON recurring_occurrences
                WHEN OLD.owner_id IS NOT NEW.owner_id
                BEGIN
                    SELECT RAISE(ABORT, 'recurring occurrence owner is immutable');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS recurring_occurrence_owner_matches_schedule
                BEFORE INSERT ON recurring_occurrences
                WHEN NOT EXISTS (
                    SELECT 1 FROM recurring_schedules
                    WHERE schedule_id=NEW.schedule_id AND owner_id=NEW.owner_id
                )
                BEGIN
                    SELECT RAISE(ABORT, 'recurring occurrence owner does not match schedule');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS recurring_occurrence_schedule_binding_immutable
                BEFORE UPDATE OF schedule_id, owner_id, scheduled_for ON recurring_occurrences
                WHEN OLD.schedule_id IS NOT NEW.schedule_id
                  OR OLD.owner_id IS NOT NEW.owner_id
                  OR OLD.scheduled_for IS NOT NEW.scheduled_for
                BEGIN
                    SELECT RAISE(ABORT, 'recurring occurrence identity is immutable');
                END
            """)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=10000")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            yield db
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        else:
            # The store uses isolation_level=None and explicit BEGIN IMMEDIATE
            # for write operations. Commit those transactions before closing;
            # otherwise SQLite rolls them back when the connection is closed.
            if db.in_transaction:
                db.commit()
        finally:
            db.close()

    @staticmethod
    def _schedule(row: sqlite3.Row) -> RecurringSchedule:
        return RecurringSchedule(
            schedule_id=row["schedule_id"], owner_id=row["owner_id"],
            name=row["name"], rule=_rule_from_json(row["rule_json"]),
            enabled=bool(row["enabled"]),
            next_due_at=datetime.fromisoformat(row["next_due_at"]),
            version=row["version"],
            workflow_definition=(json.loads(row["workflow_definition_json"])
                                 if row["workflow_definition_json"] is not None else None),
        )

    @staticmethod
    def _occurrence(row: sqlite3.Row) -> RecurringOccurrence:
        return RecurringOccurrence(
            occurrence_id=row["occurrence_id"], schedule_id=row["schedule_id"],
            owner_id=row["owner_id"],
            scheduled_for=datetime.fromisoformat(row["scheduled_for"]),
            state=row["state"], created_at=datetime.fromisoformat(row["created_at"]),
        )

    def create(
        self, *, owner_id: str, name: str, rule: RecurrenceRule,
        now: datetime | None = None,
        workflow_definition: list[dict] | None = None,
    ) -> RecurringSchedule:
        owner = _owner(owner_id)
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100 or "\x00" in name:
            raise ValueError("schedule_name_invalid")
        if not isinstance(rule, RecurrenceRule):
            raise TypeError("recurrence_rule_required")
        if workflow_definition is not None:
            from automation.workflow_store import WorkflowRunStore
            workflow_definition = WorkflowRunStore._validate_definition(workflow_definition)
        instant = _utc(now or datetime.now(timezone.utc), "now")
        next_due = rule.next_after(instant - timedelta(microseconds=1))
        timestamp = instant.isoformat()
        schedule_id = secrets.token_urlsafe(18)
        with self.erasure_fence.owner_write_guard(owner_id=owner):
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    INSERT INTO recurring_schedules (
                        schedule_id, owner_id, name, rule_json, enabled,
                        next_due_at, version, workflow_definition_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 1, ?, 0, ?, ?, ?)
                """, (schedule_id, owner, name.strip(), _rule_json(rule),
                      next_due.isoformat(),
                      json.dumps(workflow_definition, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False)
                      if workflow_definition is not None else None,
                      timestamp, timestamp))
                row = db.execute(
                    "SELECT * FROM recurring_schedules WHERE schedule_id=?",
                    (schedule_id,),
                ).fetchone()
                return self._schedule(row)

    def get(self, *, owner_id: str, schedule_id: str) -> RecurringSchedule | None:
        owner = _owner(owner_id)
        with self.erasure_fence.owner_read_guard(owner_id=owner):
            with self._connect() as db:
                row = db.execute("""
                    SELECT * FROM recurring_schedules
                    WHERE schedule_id=? AND owner_id=?
                """, (schedule_id, owner)).fetchone()
                return self._schedule(row) if row else None

    def list_schedules(self, *, owner_id: str, limit: int = 100) -> list[RecurringSchedule]:
        owner = _owner(owner_id)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit_must_be_between_1_and_500")
        with self.erasure_fence.owner_read_guard(owner_id=owner):
            with self._connect() as db:
                rows = db.execute("""
                    SELECT * FROM recurring_schedules
                    WHERE owner_id=? ORDER BY created_at DESC LIMIT ?
                """, (owner, limit)).fetchall()
                return [self._schedule(row) for row in rows]

    def set_enabled(
        self, *, owner_id: str, schedule_id: str, enabled: bool,
        expected_version: int,
    ) -> RecurringSchedule:
        owner = _owner(owner_id)
        if type(enabled) is not bool or type(expected_version) is not int or expected_version < 0:
            raise ValueError("schedule_update_invalid")
        now = datetime.now(timezone.utc).isoformat()
        with self.erasure_fence.owner_write_guard(owner_id=owner):
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                result = db.execute("""
                    UPDATE recurring_schedules
                    SET enabled=?, version=version+1, updated_at=?
                    WHERE schedule_id=? AND owner_id=? AND version=?
                """, (int(enabled), now, schedule_id, owner, expected_version))
                if result.rowcount != 1:
                    raise RecurringAutomationConflict("schedule_missing_or_version_conflict")
                row = db.execute(
                    "SELECT * FROM recurring_schedules WHERE schedule_id=?",
                    (schedule_id,),
                ).fetchone()
                return self._schedule(row)

    def materialize_due(
        self, *, owner_id: str, now: datetime | None = None,
        max_schedules: int = 25, max_catch_up: int = 100,
    ) -> list[RecurringOccurrence]:
        """Atomically turn due schedule instants into durable pending outbox rows."""
        owner = _owner(owner_id)
        instant = _utc(now or datetime.now(timezone.utc), "now")
        if type(max_schedules) is not int or not 1 <= max_schedules <= 100:
            raise ValueError("max_schedules_must_be_between_1_and_100")
        if type(max_catch_up) is not int or not 1 <= max_catch_up <= 500:
            raise ValueError("max_catch_up_must_be_between_1_and_500")
        materialized: list[RecurringOccurrence] = []
        with self.erasure_fence.owner_write_guard(owner_id=owner):
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                rows = db.execute("""
                    SELECT * FROM recurring_schedules
                    WHERE owner_id=? AND enabled=1 AND next_due_at<=?
                    ORDER BY next_due_at, schedule_id LIMIT ?
                """, (owner, instant.isoformat(), max_schedules)).fetchall()
                for row in rows:
                    rule = _rule_from_json(row["rule_json"])
                    due = datetime.fromisoformat(row["next_due_at"]).astimezone(timezone.utc)
                    count = 0
                    while due <= instant and count < max_catch_up:
                        occurrence_id = secrets.token_urlsafe(18)
                        created = instant.isoformat()
                        db.execute("""
                            INSERT OR IGNORE INTO recurring_occurrences (
                                occurrence_id, schedule_id, owner_id,
                                scheduled_for, state, created_at
                            ) VALUES (?, ?, ?, ?, 'pending', ?)
                        """, (occurrence_id, row["schedule_id"], owner,
                              due.isoformat(), created))
                        occurrence = db.execute("""
                            SELECT * FROM recurring_occurrences
                            WHERE schedule_id=? AND scheduled_for=?
                        """, (row["schedule_id"], due.isoformat())).fetchone()
                        materialized.append(self._occurrence(occurrence))
                        due = rule.next_after(due)
                        count += 1
                    db.execute("""
                        UPDATE recurring_schedules
                        SET next_due_at=?, version=version+1, updated_at=?
                        WHERE schedule_id=? AND owner_id=? AND version=?
                    """, (due.isoformat(), instant.isoformat(),
                          row["schedule_id"], owner, row["version"]))
        return materialized

    def list_pending_occurrences(
        self, *, owner_id: str, limit: int = 100,
    ) -> list[RecurringOccurrence]:
        owner = _owner(owner_id)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit_must_be_between_1_and_500")
        with self.erasure_fence.owner_read_guard(owner_id=owner):
            with self._connect() as db:
                rows = db.execute("""
                    SELECT * FROM recurring_occurrences
                    WHERE owner_id=? AND state='pending'
                    ORDER BY scheduled_for, occurrence_id LIMIT ?
                """, (owner, limit)).fetchall()
                return [self._occurrence(row) for row in rows]

    def mark_enqueued(self, *, owner_id: str, occurrence_id: str) -> RecurringOccurrence:
        """Acknowledge successful idempotent queue publication for one occurrence."""
        owner = _owner(owner_id)
        now = datetime.now(timezone.utc).isoformat()
        with self.erasure_fence.owner_write_guard(owner_id=owner):
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("""
                    SELECT * FROM recurring_occurrences
                    WHERE occurrence_id=? AND owner_id=?
                """, (occurrence_id, owner)).fetchone()
                if row is None:
                    raise KeyError("recurring_occurrence_not_found")
                if row["state"] == "pending":
                    db.execute("""
                        UPDATE recurring_occurrences
                        SET state='enqueued', enqueued_at=?
                        WHERE occurrence_id=? AND owner_id=? AND state='pending'
                    """, (now, occurrence_id, owner))
                result = db.execute("""
                    SELECT * FROM recurring_occurrences
                    WHERE occurrence_id=? AND owner_id=?
                """, (occurrence_id, owner)).fetchone()
                return self._occurrence(result)
