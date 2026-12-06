"""Durable workspace-scoped interval schedules and fenced execution occurrences.

The store records bounded task inputs and safe lifecycle metadata. It never
loads executable code: task_type must belong to the host's fixed allowlist.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import re
import sqlite3
import uuid
from typing import Any, Callable

from core.sqlite_file_security import prepare_private_sqlite_path

_WORKSPACE = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")
_TASK = re.compile(r"^[a-z][a-z0-9_.-]{1,95}$")
_IDEMPOTENCY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_MAX_TIME = 9223372036854775807


class RecurringJobError(RuntimeError):
    """A recurring schedule or occurrence operation failed."""


class RecurringJobDenied(PermissionError):
    """The actor is not authorized for the workspace action."""


class RecurringJobConflict(RecurringJobError):
    """An idempotency key or lifecycle transition conflicts with stored state."""


@dataclass(frozen=True)
class RecurringOccurrence:
    occurrence_id: str
    schedule_id: str
    workspace_id: str
    task_type: str
    input_data: dict[str, Any]
    scheduled_for: int
    attempt: int
    lease_token: str
    lease_until: int
    trigger_kind: str = "scheduled"


class RecurringJobStore:
    """SQLite-backed interval scheduler; host owns dispatch and worker lifecycle."""

    TERMINAL = frozenset({"succeeded", "failed", "cancelled"})

    def __init__(
        self, database_path: str, *, authorize: Callable,
        allowed_task_types: set[str] | frozenset[str],
        clock: Callable[[], float],
        max_input_bytes: int = 65536,
        verify_remediation: Callable | None = None,
    ) -> None:
        if not callable(authorize) or not callable(clock):
            raise TypeError("trusted authorization and clock callbacks are required")
        if not isinstance(allowed_task_types, (set, frozenset)) or not allowed_task_types:
            raise TypeError("a non-empty fixed task-type allowlist is required")
        if any(not isinstance(item, str) or not _TASK.fullmatch(item) for item in allowed_task_types):
            raise ValueError("invalid allowlisted task type")
        if type(max_input_bytes) is not int or not 1024 <= max_input_bytes <= 262144:
            raise ValueError("max_input_bytes must be from 1024 to 262144")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize = authorize
        self._allowed_task_types = frozenset(allowed_task_types)
        self._clock = clock
        self._max_input_bytes = max_input_bytes
        if verify_remediation is not None and not callable(verify_remediation):
            raise TypeError("trusted remediation verifier must be callable")
        self._verify_remediation = verify_remediation
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS recurring_schedules (
                    schedule_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    input_json TEXT NOT NULL,
                    input_sha256 TEXT NOT NULL,
                    interval_seconds INTEGER NOT NULL,
                    next_run_at INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    last_run_at INTEGER,
                    last_status TEXT NOT NULL DEFAULT 'never'
                );
                CREATE INDEX IF NOT EXISTS idx_recurring_due
                    ON recurring_schedules(workspace_id,status,next_run_at,schedule_id);
                CREATE TABLE IF NOT EXISTS recurring_idempotency (
                    workspace_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    schedule_id TEXT NOT NULL,
                    PRIMARY KEY(workspace_id,idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS recurring_occurrences (
                    occurrence_id TEXT PRIMARY KEY,
                    schedule_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    scheduled_for INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    lease_token TEXT,
                    lease_until INTEGER,
                    started_at INTEGER NOT NULL,
                    heartbeat_at INTEGER NOT NULL,
                    finished_at INTEGER,
                    outcome_category TEXT NOT NULL DEFAULT 'none',
                    result_sha256 TEXT,
                    trigger_kind TEXT NOT NULL DEFAULT 'scheduled',
                    retry_of TEXT,
                    UNIQUE(schedule_id,scheduled_for)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_recurring_one_active_per_schedule
                    ON recurring_occurrences(schedule_id) WHERE status='running';
                CREATE INDEX IF NOT EXISTS idx_recurring_occurrence_lease
                    ON recurring_occurrences(workspace_id,status,lease_until);
                CREATE INDEX IF NOT EXISTS idx_recurring_occurrence_history
                    ON recurring_occurrences(schedule_id,scheduled_for DESC);
                CREATE TABLE IF NOT EXISTS recurring_manual_idempotency (
                    workspace_id TEXT NOT NULL,
                    schedule_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    occurrence_id TEXT NOT NULL UNIQUE,
                    PRIMARY KEY(workspace_id,schedule_id,idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS recurring_retry_idempotency (
                    workspace_id TEXT NOT NULL,
                    source_occurrence_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    occurrence_id TEXT NOT NULL UNIQUE,
                    PRIMARY KEY(workspace_id,source_occurrence_id,idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS recurring_schedule_audit (
                    event_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    schedule_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS recurring_recommendation_feedback (
                    event_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    schedule_id TEXT NOT NULL,
                    pattern_id TEXT NOT NULL,
                    outcome TEXT NOT NULL CHECK(outcome IN ('accepted','rejected','deferred')),
                    actor_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    UNIQUE(workspace_id,idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_recurring_recommendation_feedback
                    ON recurring_recommendation_feedback(workspace_id,pattern_id,created_at DESC);
                CREATE TABLE IF NOT EXISTS recurring_remediation_evidence (
                    event_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    schedule_id TEXT NOT NULL,
                    pattern_id TEXT NOT NULL,
                    outcome_category TEXT NOT NULL,
                    evidence_reference TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    verified_at INTEGER NOT NULL,
                    UNIQUE(workspace_id,idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_recurring_remediation_evidence
                    ON recurring_remediation_evidence(workspace_id,verified_at DESC);
                CREATE TRIGGER IF NOT EXISTS recurring_remediation_evidence_no_update
                    BEFORE UPDATE ON recurring_remediation_evidence BEGIN
                    SELECT RAISE(ABORT,'remediation evidence is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS recurring_remediation_evidence_no_delete
                    BEFORE DELETE ON recurring_remediation_evidence BEGIN
                    SELECT RAISE(ABORT,'remediation evidence is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS recurring_recommendation_feedback_no_update
                    BEFORE UPDATE ON recurring_recommendation_feedback BEGIN
                    SELECT RAISE(ABORT,'recommendation feedback is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS recurring_recommendation_feedback_no_delete
                    BEFORE DELETE ON recurring_recommendation_feedback BEGIN
                    SELECT RAISE(ABORT,'recommendation feedback is append-only'); END;
                CREATE INDEX IF NOT EXISTS idx_recurring_audit
                    ON recurring_schedule_audit(workspace_id,created_at DESC,event_id DESC);
                CREATE TRIGGER IF NOT EXISTS recurring_audit_no_update
                    BEFORE UPDATE ON recurring_schedule_audit BEGIN
                    SELECT RAISE(ABORT,'recurring audit is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS recurring_audit_no_delete
                    BEFORE DELETE ON recurring_schedule_audit BEGIN
                    SELECT RAISE(ABORT,'recurring audit is append-only'); END;
            """)
            occurrence_columns = {row["name"] for row in db.execute("PRAGMA table_info(recurring_occurrences)")}
            if "trigger_kind" not in occurrence_columns:
                db.execute("ALTER TABLE recurring_occurrences ADD COLUMN trigger_kind TEXT NOT NULL DEFAULT 'scheduled'")
            if "retry_of" not in occurrence_columns:
                db.execute("ALTER TABLE recurring_occurrences ADD COLUMN retry_of TEXT")

    @property
    def allowed_task_types(self) -> frozenset[str]:
        """Read-only host-configured task-type allowlist."""
        return self._allowed_task_types

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _actor_id(actor: Any) -> str:
        value = getattr(actor, "user_id", None)
        if not isinstance(value, str) or not value or len(value) > 200 or value != value.strip():
            raise ValueError("actor must have a canonical user_id")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("invalid actor identity")
        return value

    def _allowed(self, actor: Any, workspace_id: str, action: str) -> str:
        if not isinstance(workspace_id, str) or not _WORKSPACE.fullmatch(workspace_id):
            raise ValueError("invalid_workspace_id")
        try:
            allowed = self._authorize(actor, action, workspace_id) is True
        except Exception:
            allowed = False
        if not allowed:
            raise RecurringJobDenied("recurring automation action denied")
        return self._actor_id(actor)

    def _now(self) -> int:
        value = self._clock()
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or value > _MAX_TIME:
            raise RecurringJobError("trusted clock returned invalid time")
        return int(value)

    @staticmethod
    def _schedule_id(value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
            raise ValueError("invalid_schedule_id")
        return value

    @staticmethod
    def _canonical_input(value: dict[str, Any], max_bytes: int) -> tuple[str, str]:
        if not isinstance(value, dict):
            raise ValueError("input_data must be an object")
        try:
            encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("input_data must be bounded JSON data") from exc
        raw = encoded.encode("utf-8")
        if len(raw) > max_bytes:
            raise ValueError("input_data exceeds configured size limit")
        return encoded, hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _audit(db, workspace_id: str, schedule_id: str, actor_id: str,
               action: str, now: int) -> None:
        db.execute("""INSERT INTO recurring_schedule_audit
            (event_id,workspace_id,schedule_id,actor_id,action,created_at)
            VALUES(?,?,?,?,?,?)""",
            (uuid.uuid4().hex, workspace_id, schedule_id, actor_id, action, now))

    def create_schedule(
        self, *, actor: Any, workspace_id: str, task_type: str,
        input_data: dict[str, Any], interval_seconds: int, first_run_at: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        actor_id = self._allowed(actor, workspace_id, "automation:manage")
        if not isinstance(task_type, str) or task_type not in self._allowed_task_types:
            raise ValueError("task_type is not in the host allowlist")
        if type(interval_seconds) is not int or not 60 <= interval_seconds <= 31 * 86400:
            raise ValueError("interval_seconds must be from 60 to 2678400")
        if type(first_run_at) is not int or first_run_at < self._now():
            raise ValueError("first_run_at must be a future Unix timestamp")
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY.fullmatch(idempotency_key):
            raise ValueError("invalid_idempotency_key")
        input_json, input_digest = self._canonical_input(input_data, self._max_input_bytes)
        request_digest = hashlib.sha256(json.dumps({
            "task_type": task_type, "input_sha256": input_digest,
            "interval_seconds": interval_seconds, "first_run_at": first_run_at,
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        now = self._now()
        schedule_id = uuid.uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT request_sha256,schedule_id FROM recurring_idempotency
                WHERE workspace_id=? AND idempotency_key=?""",
                (workspace_id, idempotency_key)).fetchone()
            if existing:
                if existing["request_sha256"] != request_digest:
                    raise RecurringJobConflict("idempotency key conflicts with prior request")
                row = db.execute("SELECT * FROM recurring_schedules WHERE schedule_id=?",
                                 (existing["schedule_id"],)).fetchone()
                if row is None:
                    raise RecurringJobError("idempotent schedule record is missing")
                return self._schedule_dict(row)
            db.execute("""INSERT INTO recurring_schedules
                (schedule_id,workspace_id,created_by,task_type,input_json,input_sha256,
                 interval_seconds,next_run_at,status,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,'active',?,?)""",
                (schedule_id, workspace_id, actor_id, task_type, input_json, input_digest,
                 interval_seconds, first_run_at, now, now))
            db.execute("""INSERT INTO recurring_idempotency
                (workspace_id,idempotency_key,request_sha256,schedule_id)
                VALUES(?,?,?,?)""", (workspace_id, idempotency_key, request_digest, schedule_id))
            self._audit(db, workspace_id, schedule_id, actor_id, "schedule.created", now)
            row = db.execute("SELECT * FROM recurring_schedules WHERE schedule_id=?",
                             (schedule_id,)).fetchone()
            db.execute("COMMIT")
        return self._schedule_dict(row)

    def _schedule_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "schedule_id": row["schedule_id"], "workspace_id": row["workspace_id"],
            "created_by": row["created_by"], "task_type": row["task_type"],
            "input_data": json.loads(row["input_json"]),
            "interval_seconds": row["interval_seconds"], "next_run_at": row["next_run_at"],
            "status": row["status"], "version": row["version"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "last_run_at": row["last_run_at"], "last_status": row["last_status"],
        }

    def get_schedule(self, *, actor: Any, workspace_id: str,
                     schedule_id: str) -> dict[str, Any] | None:
        self._allowed(actor, workspace_id, "automation:read")
        schedule = self._schedule_id(schedule_id)
        with self._connect() as db:
            row = db.execute("SELECT * FROM recurring_schedules WHERE workspace_id=? AND schedule_id=?",
                             (workspace_id, schedule)).fetchone()
        return self._schedule_dict(row) if row else None

    def list_schedules(self, *, actor: Any, workspace_id: str,
                       limit: int = 100) -> tuple[dict[str, Any], ...]:
        self._allowed(actor, workspace_id, "automation:read")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        with self._connect() as db:
            rows = db.execute("""SELECT * FROM recurring_schedules WHERE workspace_id=?
                AND status!='deleted' ORDER BY created_at DESC,schedule_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return tuple(self._schedule_dict(row) for row in rows)

    def set_status(self, *, actor: Any, workspace_id: str,
                   schedule_id: str, status: str, expected_version: int) -> dict[str, Any]:
        actor_id = self._allowed(actor, workspace_id, "automation:manage")
        schedule = self._schedule_id(schedule_id)
        if status not in {"active", "paused", "deleted"}:
            raise ValueError("invalid_schedule_status")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("invalid_expected_version")
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""UPDATE recurring_schedules
                SET status=?,version=version+1,updated_at=?
                WHERE workspace_id=? AND schedule_id=? AND version=? AND status!='deleted'""",
                (status, now, workspace_id, schedule, expected_version))
            if cursor.rowcount != 1:
                raise RecurringJobConflict("schedule version is stale or schedule is unavailable")
            self._audit(db, workspace_id, schedule, actor_id, f"schedule.{status}", now)
            row = db.execute("SELECT * FROM recurring_schedules WHERE schedule_id=?",
                             (schedule,)).fetchone()
            db.execute("COMMIT")
        return self._schedule_dict(row)

    def skip_next(self, *, actor: Any, workspace_id: str,
                  schedule_id: str, expected_version: int) -> dict[str, Any]:
        """Skip exactly one upcoming interval without changing the cadence."""
        actor_id = self._allowed(actor, workspace_id, "automation:manage")
        schedule = self._schedule_id(schedule_id)
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("invalid_expected_version")
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT next_run_at,interval_seconds,status,version
                FROM recurring_schedules
                WHERE workspace_id=? AND schedule_id=?""",
                (workspace_id, schedule)).fetchone()
            if row is None or row["status"] != "active" or row["version"] != expected_version:
                raise RecurringJobConflict("schedule version is stale or schedule is unavailable")
            next_run = row["next_run_at"]
            if next_run <= now:
                # Coalesce already-missed intervals, then skip the next future slot.
                steps = ((now - next_run) // row["interval_seconds"]) + 1
                next_run += steps * row["interval_seconds"]
            else:
                next_run += row["interval_seconds"]
            cursor = db.execute("""UPDATE recurring_schedules
                SET next_run_at=?,version=version+1,updated_at=?
                WHERE workspace_id=? AND schedule_id=? AND version=? AND status='active'""",
                (next_run, now, workspace_id, schedule, expected_version))
            if cursor.rowcount != 1:
                raise RecurringJobConflict("schedule version changed")
            self._audit(db, workspace_id, schedule, actor_id, "schedule.skipped_next", now)
            updated = db.execute("SELECT * FROM recurring_schedules WHERE schedule_id=?",
                                 (schedule,)).fetchone()
            db.execute("COMMIT")
        return self._schedule_dict(updated)

    def request_run_now(
        self, *, actor: Any, workspace_id: str, schedule_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Queue an independently idempotent manual run without shifting cadence."""
        actor_id = self._allowed(actor, workspace_id, "automation:manage")
        schedule = self._schedule_id(schedule_id)
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY.fullmatch(idempotency_key):
            raise ValueError("invalid_idempotency_key")
        request_digest = hashlib.sha256(json.dumps(
            {"schedule_id": schedule}, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        now = self._now()
        occurrence_id = hashlib.sha256(
            f"manual:{workspace_id}:{schedule}:{idempotency_key}".encode()
        ).hexdigest()[:32]
        scheduled_for = -int(occurrence_id[:15], 16) - 1
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT status FROM recurring_schedules
                WHERE workspace_id=? AND schedule_id=?""", (workspace_id, schedule)).fetchone()
            if row is None:
                raise RecurringJobConflict("schedule is unavailable for manual execution")
            prior = db.execute("""SELECT request_sha256,occurrence_id FROM recurring_manual_idempotency
                WHERE workspace_id=? AND schedule_id=? AND idempotency_key=?""",
                (workspace_id, schedule, idempotency_key)).fetchone()
            if prior:
                if prior["request_sha256"] != request_digest:
                    raise RecurringJobConflict("manual trigger idempotency conflict")
                occurrence = db.execute("""SELECT occurrence_id,status,attempt,started_at,
                    finished_at,outcome_category,result_sha256,trigger_kind
                    FROM recurring_occurrences WHERE occurrence_id=? AND workspace_id=?""",
                    (prior["occurrence_id"], workspace_id)).fetchone()
                if occurrence is None:
                    raise RecurringJobError("manual trigger record is missing")
                db.execute("COMMIT")
                return dict(occurrence)
            if row["status"] != "active":
                raise RecurringJobConflict("schedule is unavailable for manual execution")
            db.execute("""INSERT INTO recurring_occurrences
                (occurrence_id,schedule_id,workspace_id,scheduled_for,status,attempt,
                 started_at,heartbeat_at,trigger_kind)
                VALUES(?,?,?,?,'queued',0,?,?, 'manual')""",
                (occurrence_id, schedule, workspace_id, scheduled_for, now, now))
            db.execute("""INSERT INTO recurring_manual_idempotency
                (workspace_id,schedule_id,idempotency_key,request_sha256,occurrence_id)
                VALUES(?,?,?,?,?)""",
                (workspace_id, schedule, idempotency_key, request_digest, occurrence_id))
            self._audit(db, workspace_id, schedule, actor_id, "schedule.run_now_requested", now)
            db.execute("COMMIT")
        return {"occurrence_id": occurrence_id, "status": "queued", "attempt": 0,
                "started_at": now, "finished_at": None, "outcome_category": "none",
                "result_sha256": None, "trigger_kind": "manual"}

    def cancel_queued_occurrence(
        self, *, actor: Any, workspace_id: str, occurrence_id: str,
    ) -> dict[str, Any]:
        """Cancel queued work only; running work must finish or be cooperatively stopped."""
        actor_id = self._allowed(actor, workspace_id, "automation:manage")
        if not isinstance(occurrence_id, str) or not re.fullmatch(r"[0-9a-f]{32}", occurrence_id):
            raise ValueError("invalid_occurrence_id")
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT schedule_id,status,trigger_kind,retry_of
                FROM recurring_occurrences
                WHERE workspace_id=? AND occurrence_id=?""",
                (workspace_id, occurrence_id)).fetchone()
            if row is None:
                raise RecurringJobConflict("occurrence is unavailable")
            if row["status"] != "queued":
                raise RecurringJobConflict("only queued occurrences can be cancelled")
            cursor = db.execute("""UPDATE recurring_occurrences
                SET status='cancelled',finished_at=?,outcome_category='operator_cancelled'
                WHERE workspace_id=? AND occurrence_id=? AND status='queued'""",
                (now, workspace_id, occurrence_id))
            if cursor.rowcount != 1:
                raise RecurringJobConflict("occurrence state changed")
            self._audit(db, workspace_id, row["schedule_id"], actor_id,
                        "occurrence.cancelled", now)
            db.execute("COMMIT")
        return {"occurrence_id": occurrence_id, "status": "cancelled",
                "finished_at": now, "outcome_category": "operator_cancelled",
                "trigger_kind": row["trigger_kind"], "retry_of": row["retry_of"]}

    def request_retry(
        self, *, actor: Any, workspace_id: str, occurrence_id: str,
        idempotency_key: str, max_retries: int = 3,
    ) -> dict[str, Any]:
        """Queue a fresh, policy-gated retry of an eligible failed occurrence."""
        actor_id = self._allowed(actor, workspace_id, "automation:manage")
        if not isinstance(occurrence_id, str) or not re.fullmatch(r"[0-9a-f]{32}", occurrence_id):
            raise ValueError("invalid_occurrence_id")
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY.fullmatch(idempotency_key):
            raise ValueError("invalid_idempotency_key")
        if type(max_retries) is not int or not 1 <= max_retries <= 5:
            raise ValueError("max_retries must be from 1 to 5")
        request_digest = hashlib.sha256(
            json.dumps({"source_occurrence_id": occurrence_id},
                       sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("""SELECT request_sha256,occurrence_id
                FROM recurring_retry_idempotency
                WHERE workspace_id=? AND source_occurrence_id=? AND idempotency_key=?""",
                (workspace_id, occurrence_id, idempotency_key)).fetchone()
            if prior:
                if prior["request_sha256"] != request_digest:
                    raise RecurringJobConflict("retry idempotency conflict")
                saved = db.execute("""SELECT occurrence_id,status,attempt,started_at,
                    finished_at,outcome_category,result_sha256,trigger_kind,retry_of
                    FROM recurring_occurrences WHERE workspace_id=? AND occurrence_id=?""",
                    (workspace_id, prior["occurrence_id"])).fetchone()
                if saved is None:
                    raise RecurringJobError("retry occurrence record is missing")
                db.execute("COMMIT")
                return dict(saved)
            source = db.execute("""SELECT o.schedule_id,o.status,o.outcome_category,o.trigger_kind,
                s.status AS schedule_status
                FROM recurring_occurrences o JOIN recurring_schedules s
                  ON s.schedule_id=o.schedule_id
                WHERE o.workspace_id=? AND o.occurrence_id=?""",
                (workspace_id, occurrence_id)).fetchone()
            if source is None or source["status"] != "failed":
                raise RecurringJobConflict("source occurrence is not retryable")
            if source["trigger_kind"] == "retry":
                raise RecurringJobConflict("retry occurrences cannot be retried again")
            if source["outcome_category"] not in {"handler_failed", "deadline_exceeded", "lease_expired"}:
                raise RecurringJobConflict("source outcome is not eligible for retry")
            if source["schedule_status"] != "active":
                raise RecurringJobConflict("schedule is not active")
            count = db.execute("""SELECT COUNT(*) FROM recurring_occurrences
                WHERE workspace_id=? AND retry_of=?""", (workspace_id, occurrence_id)).fetchone()[0]
            if count >= max_retries:
                raise RecurringJobConflict("retry limit reached")
            retry_id = hashlib.sha256(
                f"retry:{workspace_id}:{occurrence_id}:{idempotency_key}".encode()
            ).hexdigest()[:32]
            scheduled_for = -int(retry_id[:15], 16) - 1
            db.execute("""INSERT INTO recurring_occurrences
                (occurrence_id,schedule_id,workspace_id,scheduled_for,status,attempt,
                 started_at,heartbeat_at,trigger_kind,retry_of)
                VALUES(?,?,?,?,'queued',0,?,?, 'retry',?)""",
                (retry_id, source["schedule_id"], workspace_id, scheduled_for,
                 now, now, occurrence_id))
            db.execute("""INSERT INTO recurring_retry_idempotency
                (workspace_id,source_occurrence_id,idempotency_key,request_sha256,occurrence_id)
                VALUES(?,?,?,?,?)""",
                (workspace_id, occurrence_id, idempotency_key, request_digest, retry_id))
            self._audit(db, workspace_id, source["schedule_id"], actor_id,
                        "occurrence.retry_requested", now)
            db.execute("COMMIT")
        return {"occurrence_id": retry_id, "status": "queued", "attempt": 0,
                "started_at": now, "finished_at": None, "outcome_category": "none",
                "result_sha256": None, "trigger_kind": "retry", "retry_of": occurrence_id}

    def claim_due(
        self, *, actor: Any, workspace_id: str, limit: int = 20,
        lease_seconds: int = 120, max_attempts: int = 3,
    ) -> tuple[RecurringOccurrence, ...]:
        """Claim expired leases first, then one coalesced due occurrence per schedule."""
        self._allowed(actor, workspace_id, "automation:run")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        if type(lease_seconds) is not int or not 10 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be from 10 to 3600")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be from 1 to 10")
        now = self._now()
        claimed: list[RecurringOccurrence] = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            expired = db.execute("""SELECT o.occurrence_id,o.schedule_id,o.scheduled_for,
                o.attempt,s.status AS schedule_status
                FROM recurring_occurrences o JOIN recurring_schedules s
                  ON s.schedule_id=o.schedule_id
                WHERE o.workspace_id=? AND o.status='running' AND o.lease_until<=?
                ORDER BY o.lease_until,o.occurrence_id LIMIT ?""",
                (workspace_id, now, limit)).fetchall()
            for item in expired:
                if item["schedule_status"] != "active":
                    db.execute("""UPDATE recurring_occurrences SET status='cancelled',
                        lease_token=NULL,lease_until=NULL,finished_at=?,
                        outcome_category='schedule_inactive' WHERE occurrence_id=?
                        AND status="running" AND lease_until<=?""",
                        (now, item["occurrence_id"], now))
                    continue
                if item["attempt"] >= max_attempts:
                    db.execute("""UPDATE recurring_occurrences SET status='failed',
                        lease_token=NULL,lease_until=NULL,finished_at=?,
                        outcome_category='lease_expired' WHERE occurrence_id=?
                        AND status='running' AND lease_until<=?""",
                        (now, item["occurrence_id"], now))
                    db.execute("""UPDATE recurring_schedules SET last_status='failed'
                        WHERE schedule_id=? AND workspace_id=?""",
                        (item["schedule_id"], workspace_id))
                    continue
                token = uuid.uuid4().hex
                until = now + lease_seconds
                cursor = db.execute("""UPDATE recurring_occurrences SET attempt=attempt+1,
                    lease_token=?,lease_until=?,heartbeat_at=?,started_at=?
                    WHERE occurrence_id=? AND status='running' AND lease_until<=?""",
                    (token, until, now, now, item["occurrence_id"], now))
                if cursor.rowcount == 1:
                    claimed.append(self._occurrence(db, item["occurrence_id"], token))
            manual_rows = db.execute("""SELECT o.occurrence_id,o.schedule_id,s.status AS schedule_status
                FROM recurring_occurrences o JOIN recurring_schedules s
                  ON s.schedule_id=o.schedule_id
                WHERE o.workspace_id=? AND o.status='queued' AND o.trigger_kind IN ('manual','retry')
                ORDER BY o.started_at,o.occurrence_id LIMIT ?""",
                (workspace_id, limit - len(claimed))).fetchall()
            for item in manual_rows:
                if item["schedule_status"] != "active":
                    db.execute("""UPDATE recurring_occurrences SET status='cancelled',finished_at=?,
                        outcome_category='schedule_inactive' WHERE occurrence_id=? AND status='queued'""",
                        (now, item["occurrence_id"]))
                    continue
                token = uuid.uuid4().hex
                until = now + lease_seconds
                cursor = db.execute("""UPDATE recurring_occurrences SET status='running',attempt=1,
                    lease_token=?,lease_until=?,heartbeat_at=?,started_at=?
                    WHERE occurrence_id=? AND status='queued'""",
                    (token, until, now, now, item["occurrence_id"]))
                if cursor.rowcount == 1:
                    claimed.append(self._occurrence(db, item["occurrence_id"], token))
            remaining = limit - len(claimed)
            if remaining > 0:
                schedules = db.execute("""SELECT schedule_id,task_type,input_json,next_run_at,
                    interval_seconds FROM recurring_schedules
                    WHERE workspace_id=? AND status='active' AND next_run_at<=?
                      AND NOT EXISTS (SELECT 1 FROM recurring_occurrences o
                        WHERE o.schedule_id=recurring_schedules.schedule_id AND o.status='running')
                    ORDER BY next_run_at,schedule_id LIMIT ?""",
                    (workspace_id, now, remaining)).fetchall()
                for schedule in schedules:
                    due_at = schedule["next_run_at"]
                    occurrence_id = hashlib.sha256(
                        f'{schedule["schedule_id"]}:{due_at}'.encode()
                    ).hexdigest()[:32]
                    token = uuid.uuid4().hex
                    until = now + lease_seconds
                    db.execute("""INSERT OR IGNORE INTO recurring_occurrences
                        (occurrence_id,schedule_id,workspace_id,scheduled_for,status,attempt,
                         lease_token,lease_until,started_at,heartbeat_at)
                        VALUES(?,?,?,?,'running',1,?,?,?,?)""",
                        (occurrence_id, schedule["schedule_id"], workspace_id, due_at,
                         token, until, now, now))
                    row = db.execute("SELECT status,lease_until,lease_token FROM recurring_occurrences WHERE occurrence_id=?",
                                     (occurrence_id,)).fetchone()
                    if row["status"] != "running" or row["lease_until"] != until or row["lease_token"] != token:
                        continue
                    # Coalesce missed intervals: one run now, no burst of old work.
                    steps = ((now - due_at) // schedule["interval_seconds"]) + 1
                    next_run = due_at + steps * schedule["interval_seconds"]
                    db.execute("""UPDATE recurring_schedules SET next_run_at=?,updated_at=?
                        WHERE schedule_id=? AND workspace_id=? AND status='active'""",
                        (next_run, now, schedule["schedule_id"], workspace_id))
                    claimed.append(self._occurrence(db, occurrence_id, token))
            db.execute("COMMIT")
        return tuple(claimed)

    def _occurrence(self, db, occurrence_id: str, token: str) -> RecurringOccurrence:
        row = db.execute("""SELECT o.occurrence_id,o.schedule_id,o.workspace_id,
            o.scheduled_for,o.attempt,o.lease_until,o.trigger_kind,s.task_type,s.input_json
            FROM recurring_occurrences o JOIN recurring_schedules s
              ON s.schedule_id=o.schedule_id
            WHERE o.occurrence_id=? AND o.lease_token=? AND o.status='running'""",
            (occurrence_id, token)).fetchone()
        if row is None:
            raise RecurringJobError("claimed occurrence could not be loaded")
        return RecurringOccurrence(
            occurrence_id=row["occurrence_id"], schedule_id=row["schedule_id"],
            workspace_id=row["workspace_id"], task_type=row["task_type"],
            input_data=json.loads(row["input_json"]), scheduled_for=row["scheduled_for"],
            attempt=row["attempt"], lease_token=token, lease_until=row["lease_until"],
            trigger_kind=row["trigger_kind"],
        )

    def heartbeat(self, *, actor: Any, workspace_id: str, occurrence_id: str,
                  lease_token: str, lease_seconds: int = 120) -> bool:
        self._allowed(actor, workspace_id, "automation:run")
        if not isinstance(occurrence_id, str) or not re.fullmatch(r"[0-9a-f]{32}", occurrence_id):
            raise ValueError("invalid_occurrence_id")
        if not isinstance(lease_token, str) or not re.fullmatch(r"[0-9a-f]{32}", lease_token):
            raise ValueError("invalid_lease_token")
        if type(lease_seconds) is not int or not 10 <= lease_seconds <= 3600:
            raise ValueError("invalid_lease_seconds")
        now = self._now()
        with self._connect() as db:
            cursor = db.execute("""UPDATE recurring_occurrences SET heartbeat_at=?,lease_until=?
                WHERE occurrence_id=? AND workspace_id=? AND status='running'
                  AND lease_token=? AND lease_until>?""",
                (now, now + lease_seconds, occurrence_id, workspace_id, lease_token, now))
            return cursor.rowcount == 1

    def finish(self, *, actor: Any, workspace_id: str, occurrence_id: str,
               lease_token: str, status: str, outcome_category: str = "none",
               result_bytes: bytes | None = None) -> bool:
        self._allowed(actor, workspace_id, "automation:run")
        if status not in self.TERMINAL:
            raise ValueError("invalid_terminal_status")
        if outcome_category not in {"none", "handler_failed", "deadline_exceeded",
                                    "cancelled", "lease_expired", "policy_denied", "schedule_inactive"}:
            raise ValueError("invalid_outcome_category")
        if status == "succeeded":
            if (outcome_category != "none" or not isinstance(result_bytes, bytes)
                    or not result_bytes or len(result_bytes) > 4 * 1024 * 1024):
                raise ValueError("successful run requires bounded non-empty result bytes and no failure")
            result_digest = hashlib.sha256(result_bytes).hexdigest()
        else:
            if outcome_category == "none" or result_bytes is not None:
                raise ValueError("failed/cancelled run requires a failure category and no result bytes")
            result_digest = None
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT schedule_id FROM recurring_occurrences
                WHERE occurrence_id=? AND workspace_id=? AND status='running'
                  AND lease_token=? AND lease_until>?""",
                (occurrence_id, workspace_id, lease_token, now)).fetchone()
            if row is None:
                return False
            db.execute("""UPDATE recurring_occurrences SET status=?,lease_token=NULL,
                lease_until=NULL,finished_at=?,outcome_category=?,result_sha256=?
                WHERE occurrence_id=? AND workspace_id=? AND status='running'
                  AND lease_token=?""",
                (status, now, outcome_category, result_digest,
                 occurrence_id, workspace_id, lease_token))
            db.execute("""UPDATE recurring_schedules SET last_run_at=?,last_status=?
                WHERE schedule_id=? AND workspace_id=?""",
                (now, status, row["schedule_id"], workspace_id))
            db.execute("COMMIT")
        return True

    def list_occurrences(self, *, actor: Any, workspace_id: str,
                         schedule_id: str, limit: int = 50) -> tuple[dict[str, Any], ...]:
        self._allowed(actor, workspace_id, "automation:read")
        schedule = self._schedule_id(schedule_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        with self._connect() as db:
            rows = db.execute("""SELECT occurrence_id,scheduled_for,status,attempt,
                started_at,heartbeat_at,finished_at,outcome_category,result_sha256,trigger_kind,retry_of
                FROM recurring_occurrences WHERE workspace_id=? AND schedule_id=?
                ORDER BY started_at DESC,occurrence_id DESC LIMIT ?""",
                (workspace_id, schedule, limit)).fetchall()
        return tuple(dict(row) for row in rows)

    def list_stale_occurrences(
        self, *, actor: Any, workspace_id: str, limit: int = 50,
    ) -> tuple[dict[str, Any], ...]:
        """Inspect expired running leases without exposing payloads or lease credentials."""
        self._allowed(actor, workspace_id, "automation:read")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        now = self._now()
        with self._connect() as db:
            rows = db.execute("""SELECT o.occurrence_id,o.schedule_id,o.status,
                o.attempt,o.started_at,o.heartbeat_at,o.lease_until,o.trigger_kind,
                o.retry_of,s.status AS schedule_status
                FROM recurring_occurrences o
                JOIN recurring_schedules s ON s.schedule_id=o.schedule_id
                WHERE o.workspace_id=? AND o.status='running' AND o.lease_until<=?
                ORDER BY o.lease_until,o.occurrence_id LIMIT ?""",
                (workspace_id, now, limit)).fetchall()
        return tuple({
            "occurrence_id": row["occurrence_id"],
            "schedule_id": row["schedule_id"],
            "status": row["status"],
            "attempt": row["attempt"],
            "started_at": row["started_at"],
            "heartbeat_at": row["heartbeat_at"],
            "lease_until": row["lease_until"],
            "stale_seconds": max(0, now - row["lease_until"]),
            "schedule_status": row["schedule_status"],
            "trigger_kind": row["trigger_kind"],
            "retry_of": row["retry_of"],
        } for row in rows)

    def reliability_report(
        self, *, actor: Any, workspace_id: str, window_days: int = 7,
        min_sample: int = 5, limit: int = 100,
    ) -> dict[str, Any]:
        """Return rolling execution reliability with a conservative Wilson score."""
        self._allowed(actor, workspace_id, "automation:read")
        if type(window_days) is not int or not 1 <= window_days <= 30:
            raise ValueError("window_days must be from 1 to 30")
        if type(min_sample) is not int or not 3 <= min_sample <= 100:
            raise ValueError("min_sample must be from 3 to 100")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        now = self._now()
        since = max(0, now - window_days * 86400)

        def summarize(row):
            succeeded = int(row["succeeded"] or 0)
            failed = int(row["failed"] or 0)
            attempted = succeeded + failed
            rate = succeeded / attempted if attempted else None
            if attempted:
                # 95% Wilson lower confidence bound; avoids overrating tiny samples.
                z = 1.96
                denominator = 1 + z * z / attempted
                center = rate + z * z / (2 * attempted)
                margin = z * ((rate * (1 - rate) / attempted
                               + z * z / (4 * attempted * attempted)) ** 0.5)
                score = max(0.0, (center - margin) / denominator) * 100
            else:
                score = None
            return {
                "succeeded": succeeded, "failed": failed,
                "policy_denied": int(row["policy_denied"] or 0),
                "attempted": attempted,
                "success_rate_percent": round(rate * 100, 2) if rate is not None else None,
                "reliability_score": round(score, 2) if score is not None else None,
                "confidence": "insufficient_data" if attempted < min_sample else "usable",
                "average_duration_seconds": (
                    round(float(row["average_duration"]), 2)
                    if row["average_duration"] is not None else None
                ),
            }

        with self._connect() as db:
            overall = db.execute("""SELECT
                SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS succeeded,
                SUM(CASE WHEN status='failed' AND outcome_category!='policy_denied'
                    THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN outcome_category='policy_denied' THEN 1 ELSE 0 END) AS policy_denied,
                AVG(CASE WHEN status IN ('succeeded','failed')
                    AND outcome_category!='policy_denied'
                    THEN finished_at-started_at END) AS average_duration
                FROM recurring_occurrences
                WHERE workspace_id=? AND finished_at>=?""",
                (workspace_id, since)).fetchone()
            rows = db.execute("""SELECT o.schedule_id,
                SUM(CASE WHEN o.status='succeeded' THEN 1 ELSE 0 END) AS succeeded,
                SUM(CASE WHEN o.status='failed' AND o.outcome_category!='policy_denied'
                    THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN o.outcome_category='policy_denied' THEN 1 ELSE 0 END) AS policy_denied,
                AVG(CASE WHEN o.status IN ('succeeded','failed')
                    AND o.outcome_category!='policy_denied'
                    THEN o.finished_at-o.started_at END) AS average_duration
                FROM recurring_occurrences o
                WHERE o.workspace_id=? AND o.finished_at>=?
                GROUP BY o.schedule_id ORDER BY COUNT(*) DESC,o.schedule_id LIMIT ?""",
                (workspace_id, since, limit)).fetchall()
        overall_metrics = summarize(overall)
        return {
            "generated_at": now, "window_days": window_days,
            "minimum_sample": min_sample, "overall": overall_metrics,
            "schedules": tuple({
                "schedule_id": row["schedule_id"], **summarize(row),
            } for row in rows),
        }

    def duration_anomaly_report(
        self, *, actor: Any, workspace_id: str, baseline_days: int = 14,
        recent_days: int = 3, min_sample: int = 5, limit: int = 100,
    ) -> dict[str, Any]:
        """Compare recent run durations with a prior, non-overlapping robust baseline."""
        self._allowed(actor, workspace_id, "automation:read")
        if type(baseline_days) is not int or not 7 <= baseline_days <= 30:
            raise ValueError("baseline_days must be from 7 to 30")
        if type(recent_days) is not int or not 1 <= recent_days <= 7:
            raise ValueError("recent_days must be from 1 to 7")
        if type(min_sample) is not int or not 5 <= min_sample <= 100:
            raise ValueError("min_sample must be from 5 to 100")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        from statistics import median
        now = self._now()
        recent_since = max(0, now - recent_days * 86400)
        baseline_since = max(0, recent_since - baseline_days * 86400)
        anomalies = []
        evaluated = 0
        insufficient = 0
        with self._connect() as db:
            schedules = db.execute("""SELECT schedule_id,COUNT(*) AS samples
                FROM recurring_occurrences
                WHERE workspace_id=? AND finished_at>=? AND finished_at<?
                  AND status IN ('succeeded','failed') AND outcome_category!='policy_denied'
                GROUP BY schedule_id ORDER BY samples DESC,schedule_id LIMIT ?""",
                (workspace_id, baseline_since, recent_since, limit)).fetchall()
            for schedule in schedules:
                sid = schedule["schedule_id"]
                baseline_rows = db.execute("""SELECT finished_at-started_at AS duration
                    FROM recurring_occurrences
                    WHERE workspace_id=? AND schedule_id=? AND finished_at>=? AND finished_at<?
                      AND finished_at<=? AND status IN ('succeeded','failed')
                      AND outcome_category!='policy_denied'
                    ORDER BY finished_at DESC,occurrence_id DESC LIMIT 1000""",
                    (workspace_id, sid, baseline_since, recent_since, now)).fetchall()
                recent_rows = db.execute("""SELECT finished_at-started_at AS duration
                    FROM recurring_occurrences
                    WHERE workspace_id=? AND schedule_id=? AND finished_at>=?
                      AND finished_at<=? AND status IN ('succeeded','failed')
                      AND outcome_category!='policy_denied'
                    ORDER BY finished_at DESC,occurrence_id DESC LIMIT 1000""",
                    (workspace_id, sid, recent_since, now)).fetchall()
                values = [int(row["duration"]) for row in baseline_rows
                          if row["duration"] is not None and row["duration"] >= 0]
                recent = [int(row["duration"]) for row in recent_rows
                          if row["duration"] is not None and row["duration"] >= 0]
                if len(values) < min_sample:
                    insufficient += 1
                    continue
                center = float(median(values))
                mad = float(median([abs(value - center) for value in values]))
                # A 3.5 scaled-MAD fence is robust to isolated historical outliers.
                # When MAD is zero, use a conservative 50% relative allowance + 1s.
                threshold = center + 3.5 * 1.4826 * mad if mad else center * 1.5 + 1.0
                outliers = [value for value in recent if value > threshold]
                evaluated += 1
                if outliers:
                    anomalies.append({
                        "schedule_id": sid, "baseline_samples": len(values),
                        "recent_samples": len(recent), "baseline_median_seconds": round(center, 2),
                        "baseline_mad_seconds": round(mad, 2),
                        "anomaly_threshold_seconds": round(threshold, 2),
                        "anomalous_runs": len(outliers),
                        "max_recent_duration_seconds": max(recent),
                        "status": "duration_anomaly",
                    })
        anomalies.sort(key=lambda item: (-item["anomalous_runs"],
                                         -item["max_recent_duration_seconds"], item["schedule_id"]))
        return {
            "generated_at": now, "baseline_days": baseline_days,
            "recent_days": recent_days, "minimum_baseline_sample": min_sample,
            "evaluated_schedules": evaluated, "insufficient_baseline_schedules": insufficient,
            "anomalies": anomalies[:limit],
            "automatic_actions_taken": 0,
        }

    def record_recommendation_feedback(
        self, *, actor: Any, workspace_id: str, schedule_id: str,
        outcome_category: str, outcome: str, idempotency_key: str,
    ) -> dict[str, Any]:
        """Append bounded operator feedback for a currently evidenced recommendation."""
        actor_id = self._allowed(actor, workspace_id, "automation:manage")
        schedule = self._schedule_id(schedule_id)
        if outcome_category not in {"handler_failed", "deadline_exceeded", "lease_expired", "policy_denied", "schedule_inactive", "cancelled"}:
            raise ValueError("invalid_outcome_category")
        if outcome not in {"accepted", "rejected", "deferred"}:
            raise ValueError("invalid_feedback_outcome")
        if not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", idempotency_key):
            raise ValueError("invalid_idempotency_key")
        categories = {
            "handler_failed", "deadline_exceeded", "lease_expired",
            "policy_denied", "schedule_inactive", "cancelled",
        }
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT event_id,request_sha256,outcome
                FROM recurring_recommendation_feedback
                WHERE workspace_id=? AND idempotency_key=?""",
                (workspace_id, idempotency_key)).fetchone()
            if existing is not None:
                expected = hashlib.sha256(
                    f"{schedule}|{outcome_category}|{outcome}".encode("utf-8")
                ).hexdigest()
                if existing["request_sha256"] != expected:
                    db.execute("ROLLBACK")
                    raise RecurringJobConflict("idempotency key reused with different feedback")
                db.execute("COMMIT")
                replay_pattern_id = hashlib.sha256(
                    f"{workspace_id}|{schedule}|{outcome_category}".encode("utf-8")
                ).hexdigest()
                return {"event_id": existing["event_id"], "pattern_id": replay_pattern_id,
                        "outcome": existing["outcome"], "replayed": True}
            row = db.execute("""SELECT COUNT(*) AS count FROM recurring_occurrences
                WHERE workspace_id=? AND schedule_id=? AND outcome_category=?
                  AND status IN ('failed','cancelled') AND finished_at>=? AND finished_at<=?""",
                (workspace_id, schedule, outcome_category, max(0, now - 30 * 86400), now)).fetchone()
            if outcome_category not in categories or int(row["count"]) < 2:
                db.execute("ROLLBACK")
                raise RecurringJobConflict("recommendation is no longer evidenced")
            pattern_id = hashlib.sha256(
                f"{workspace_id}|{schedule}|{outcome_category}".encode("utf-8")
            ).hexdigest()
            digest = hashlib.sha256(f"{schedule}|{outcome_category}|{outcome}".encode("utf-8")).hexdigest()
            event_id = uuid.uuid4().hex
            db.execute("""INSERT INTO recurring_recommendation_feedback
                (event_id,workspace_id,schedule_id,pattern_id,outcome,actor_id,
                 idempotency_key,request_sha256,created_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (event_id, workspace_id, schedule, pattern_id, outcome,
                 actor_id, idempotency_key, digest, now))
            db.execute("COMMIT")
        return {"event_id": event_id, "pattern_id": pattern_id, "outcome": outcome, "replayed": False}

    def record_verified_remediation(
        self, *, actor: Any, workspace_id: str, schedule_id: str,
        outcome_category: str, evidence_reference: str, idempotency_key: str,
    ) -> dict[str, Any]:
        """Record remediation only when a trusted host verifier confirms external evidence."""
        actor_id = self._allowed(actor, workspace_id, "automation:manage")
        schedule = self._schedule_id(schedule_id)
        categories = {"handler_failed", "deadline_exceeded", "lease_expired",
                      "policy_denied", "schedule_inactive", "cancelled"}
        if outcome_category not in categories:
            raise ValueError("invalid_outcome_category")
        if not isinstance(evidence_reference, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{8,160}", evidence_reference):
            raise ValueError("invalid_evidence_reference")
        if not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", idempotency_key):
            raise ValueError("invalid_idempotency_key")
        if self._verify_remediation is None:
            raise PermissionError("trusted_remediation_verifier_unavailable")
        pattern_id = hashlib.sha256(
            f"{workspace_id}|{schedule}|{outcome_category}".encode("utf-8")
        ).hexdigest()
        digest = hashlib.sha256(
            f"{schedule}|{outcome_category}|{evidence_reference}".encode("utf-8")
        ).hexdigest()
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT event_id,request_sha256,pattern_id,verified_at
                FROM recurring_remediation_evidence WHERE workspace_id=? AND idempotency_key=?""",
                (workspace_id, idempotency_key)).fetchone()
            if existing is not None:
                if existing["request_sha256"] != digest:
                    db.execute("ROLLBACK")
                    raise RecurringJobConflict("idempotency key reused with different remediation")
                db.execute("COMMIT")
                return {"event_id": existing["event_id"], "pattern_id": existing["pattern_id"],
                        "verified_at": int(existing["verified_at"]), "replayed": True}
            count = db.execute("""SELECT COUNT(*) AS count FROM recurring_occurrences
                WHERE workspace_id=? AND schedule_id=? AND outcome_category=?
                  AND status IN ('failed','cancelled') AND finished_at>=? AND finished_at<=?""",
                (workspace_id, schedule, outcome_category, max(0, now - 30 * 86400), now)).fetchone()
            if int(count["count"]) < 2:
                db.execute("ROLLBACK")
                raise RecurringJobConflict("failure pattern is no longer evidenced")
            db.execute("COMMIT")
        try:
            verified = self._verify_remediation(
                actor, workspace_id, schedule, outcome_category, evidence_reference,
            )
        except Exception:
            raise PermissionError("remediation_evidence_verification_failed") from None
        if verified is not True:
            raise PermissionError("remediation_evidence_verification_failed")
        event_id = uuid.uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT event_id,request_sha256,pattern_id,verified_at
                FROM recurring_remediation_evidence WHERE workspace_id=? AND idempotency_key=?""",
                (workspace_id, idempotency_key)).fetchone()
            if existing is not None:
                if existing["request_sha256"] != digest:
                    db.execute("ROLLBACK")
                    raise RecurringJobConflict("idempotency key reused with different remediation")
                db.execute("COMMIT")
                return {"event_id": existing["event_id"], "pattern_id": existing["pattern_id"],
                        "verified_at": int(existing["verified_at"]), "replayed": True}
            db.execute("""INSERT INTO recurring_remediation_evidence
                (event_id,workspace_id,schedule_id,pattern_id,outcome_category,
                 evidence_reference,actor_id,idempotency_key,request_sha256,verified_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (event_id, workspace_id, schedule, pattern_id, outcome_category,
                 evidence_reference, actor_id, idempotency_key, digest, now))
            db.execute("COMMIT")
        return {"event_id": event_id, "pattern_id": pattern_id,
                "verified_at": now, "replayed": False}

    def remediation_effectiveness_report(
        self, *, actor: Any, workspace_id: str, min_sample: int = 5,
        window_days: int = 7, limit: int = 50,
    ) -> dict[str, Any]:
        self._allowed(actor, workspace_id, "automation:read")
        if type(min_sample) is not int or not 3 <= min_sample <= 100:
            raise ValueError("min_sample must be from 3 to 100")
        if type(window_days) is not int or not 1 <= window_days <= 30:
            raise ValueError("window_days must be from 1 to 30")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        window_seconds = window_days * 86400
        now = self._now()
        with self._connect() as db:
            evidence = db.execute("""SELECT schedule_id,pattern_id,outcome_category,verified_at
                FROM recurring_remediation_evidence WHERE workspace_id=?
                ORDER BY verified_at DESC,event_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
            reports = []
            for item in evidence:
                marker = int(item["verified_at"])
                before_start = max(0, marker - window_seconds)
                after_end = marker + window_seconds
                rows = db.execute("""SELECT
                    SUM(CASE WHEN finished_at>=? AND finished_at<? AND status='succeeded' THEN 1 ELSE 0 END) AS before_ok,
                    SUM(CASE WHEN finished_at>=? AND finished_at<? AND status='failed' THEN 1 ELSE 0 END) AS before_fail,
                    SUM(CASE WHEN finished_at>=? AND finished_at<? AND status='succeeded' THEN 1 ELSE 0 END) AS after_ok,
                    SUM(CASE WHEN finished_at>=? AND finished_at<? AND status='failed' THEN 1 ELSE 0 END) AS after_fail
                    FROM recurring_occurrences WHERE workspace_id=? AND schedule_id=?
                      AND finished_at IS NOT NULL AND finished_at<=?
                      AND outcome_category!='policy_denied'""",
                    (before_start, marker, before_start, marker, marker, after_end,
                     marker, after_end, workspace_id, item["schedule_id"], now)).fetchone()
                before_n = int(rows["before_ok"] or 0) + int(rows["before_fail"] or 0)
                after_n = int(rows["after_ok"] or 0) + int(rows["after_fail"] or 0)
                before_rate = int(rows["before_ok"] or 0) / before_n if before_n else None
                after_rate = int(rows["after_ok"] or 0) / after_n if after_n else None
                reports.append({
                    "pattern_id": item["pattern_id"], "outcome_category": item["outcome_category"],
                    "verified_at": marker, "window_days": window_days,
                    "before": {"attempted": before_n, "success_rate_percent":
                               round(before_rate * 100, 2) if before_rate is not None else None},
                    "after": {"attempted": after_n, "success_rate_percent":
                              round(after_rate * 100, 2) if after_rate is not None else None},
                    "assessment": ("insufficient_data" if before_n < min_sample or after_n < min_sample or now < after_end
                                   else "observed_improvement" if after_rate > before_rate
                                   else "no_observed_improvement"),
                    "causal_claim": False,
                })
        return {"remediations": tuple(reports),
                "interpretation": "observational_before_after_not_causal",
                "window_days": window_days,
                "automatic_actions_taken": 0}

    def recommendation_lifecycle_report(
        self, *, actor: Any, workspace_id: str, window_days: int = 7,
        min_occurrences: int = 2, min_sample: int = 5, limit: int = 50,
    ) -> dict[str, Any]:
        """Join repeated patterns, operator feedback and verified outcomes without inferring causality."""
        self._allowed(actor, workspace_id, "automation:read")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        patterns = self.failure_pattern_report(
            actor=actor, workspace_id=workspace_id, window_days=window_days,
            min_occurrences=min_occurrences, limit=limit,
        )["repeated_patterns"]
        feedback = self.recommendation_feedback_report(
            actor=actor, workspace_id=workspace_id, limit=limit,
        )["feedback"]
        effectiveness = self.remediation_effectiveness_report(
            actor=actor, workspace_id=workspace_id, min_sample=min_sample,
            window_days=window_days, limit=limit,
        )["remediations"]
        by_pattern: dict[str, dict[str, Any]] = {}
        for item in patterns:
            by_pattern[item["pattern_id"]] = {
                "pattern_id": item["pattern_id"], "schedule_id": item["schedule_id"],
                "outcome_category": item["outcome_category"],
                "occurrences": item["occurrences"], "latest_failure_at": item["latest_at"],
                "operator_feedback": {}, "verified_remediation": False,
                "effectiveness": None, "lifecycle_stage": "awaiting_operator_feedback",
            }
        for item in feedback:
            row = by_pattern.setdefault(item["pattern_id"], {
                "pattern_id": item["pattern_id"], "schedule_id": None,
                "outcome_category": None, "occurrences": None, "latest_failure_at": None,
                "operator_feedback": {}, "verified_remediation": False,
                "effectiveness": None, "lifecycle_stage": "operator_feedback_recorded",
            })
            row["operator_feedback"][item["outcome"]] = {
                "count": item["count"], "latest_at": item["latest_at"],
            }
            latest_feedback = row.get("_latest_feedback")
            if latest_feedback is None or item["latest_at"] > latest_feedback["latest_at"]:
                row["_latest_feedback"] = {
                    "outcome": item["outcome"], "latest_at": item["latest_at"],
                }
        for item in effectiveness:
            row = by_pattern.setdefault(item["pattern_id"], {
                "pattern_id": item["pattern_id"], "schedule_id": None,
                "outcome_category": item["outcome_category"], "occurrences": None,
                "latest_failure_at": None, "operator_feedback": {},
                "verified_remediation": False, "effectiveness": None,
                "lifecycle_stage": "verified_remediation_recorded",
            })
            row["verified_remediation"] = True
            row["outcome_category"] = item["outcome_category"]
            row["effectiveness"] = item
            row["lifecycle_stage"] = (
                "verified_remediation_outcome_pending"
                if item["assessment"] == "insufficient_data"
                else "outcome_assessed_observed_improvement"
                if item["assessment"] == "observed_improvement"
                else "outcome_assessed_no_observed_improvement"
            )
        for row in by_pattern.values():
            latest_feedback = row.pop("_latest_feedback", None)
            if row["verified_remediation"] or latest_feedback is None:
                continue
            if latest_feedback["outcome"] == "rejected":
                row["lifecycle_stage"] = "operator_rejected"
            elif latest_feedback["outcome"] == "deferred":
                row["lifecycle_stage"] = "operator_deferred"
            elif latest_feedback["outcome"] == "accepted":
                row["lifecycle_stage"] = "operator_accepted_awaiting_verified_remediation"
        ordered = sorted(
            by_pattern.values(),
            key=lambda row: (
                row["latest_failure_at"] or 0,
                (row["effectiveness"] or {}).get("verified_at", 0),
                row["pattern_id"],
            ),
            reverse=True,
        )[:limit]
        return {
            "patterns": tuple(ordered),
            "interpretation": "lifecycle_tracking_is_observational_not_causal",
            "automatic_actions_taken": 0,
        }

    def recommendation_feedback_report(
        self, *, actor: Any, workspace_id: str, limit: int = 100,
    ) -> dict[str, Any]:
        self._allowed(actor, workspace_id, "automation:read")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        with self._connect() as db:
            rows = db.execute("""SELECT pattern_id,outcome,COUNT(*) AS count,
                MAX(created_at) AS latest_at
                FROM recurring_recommendation_feedback WHERE workspace_id=?
                GROUP BY pattern_id,outcome ORDER BY latest_at DESC,pattern_id,outcome
                LIMIT ?""", (workspace_id, limit)).fetchall()
            totals = db.execute("""SELECT outcome,COUNT(*) AS count
                FROM recurring_recommendation_feedback WHERE workspace_id=?
                GROUP BY outcome ORDER BY outcome""", (workspace_id,)).fetchall()
        return {
            "feedback": tuple({
                "pattern_id": row["pattern_id"], "outcome": row["outcome"],
                "count": int(row["count"]), "latest_at": int(row["latest_at"]),
            } for row in rows),
            "totals": {row["outcome"]: int(row["count"]) for row in totals},
            "interpretation": "operator_feedback_not_verified_effectiveness",
        }

    def failure_pattern_report(
        self, *, actor: Any, workspace_id: str, window_days: int = 7,
        min_occurrences: int = 2, limit: int = 100,
    ) -> dict[str, Any]:
        """Summarize repeated failure categories without reading task inputs or outputs."""
        self._allowed(actor, workspace_id, "automation:read")
        if type(window_days) is not int or not 1 <= window_days <= 30:
            raise ValueError("window_days must be from 1 to 30")
        if type(min_occurrences) is not int or not 2 <= min_occurrences <= 20:
            raise ValueError("min_occurrences must be from 2 to 20")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        guidance = {
            "handler_failed": (
                "Inspect the trusted handler's sanitized operational logs and dependency health; "
                "verify downstream idempotency before retrying."
            ),
            "deadline_exceeded": (
                "Review bounded executor timeout, dependency latency and workload sizing; "
                "do not increase limits without capacity review."
            ),
            "lease_expired": (
                "Inspect worker liveness, heartbeat cadence and host recovery; an expired lease "
                "alone does not prove the worker stopped."
            ),
            "policy_denied": (
                "Review current workspace consent, occurrence-specific approval and budget policy; "
                "do not bypass policy checks."
            ),
            "schedule_inactive": (
                "Check whether the schedule was paused or deactivated before dispatch; "
                "resume only with workspace authorization."
            ),
            "cancelled": "Review the authorized cancellation decision and expected schedule behavior.",
        }
        now = self._now()
        since = max(0, now - window_days * 86400)
        with self._connect() as db:
            rows = db.execute("""SELECT schedule_id,outcome_category,
                COUNT(*) AS occurrences,MAX(finished_at) AS latest_at
                FROM recurring_occurrences
                WHERE workspace_id=? AND status IN ('failed','cancelled')
                  AND finished_at>=? AND finished_at<=?
                GROUP BY schedule_id,outcome_category
                HAVING COUNT(*)>=?
                ORDER BY occurrences DESC,latest_at DESC,schedule_id,outcome_category
                LIMIT ?""",
                (workspace_id, since, now, min_occurrences, limit)).fetchall()
            totals = db.execute("""SELECT outcome_category,COUNT(*) AS occurrences,
                COUNT(DISTINCT schedule_id) AS affected_schedules
                FROM recurring_occurrences
                WHERE workspace_id=? AND status IN ('failed','cancelled')
                  AND finished_at>=? AND finished_at<=?
                GROUP BY outcome_category ORDER BY occurrences DESC,outcome_category""",
                (workspace_id, since, now)).fetchall()
            daily = db.execute("""SELECT strftime('%Y-%m-%d',finished_at,'unixepoch') AS day,
                outcome_category,COUNT(*) AS occurrences,
                COUNT(DISTINCT schedule_id) AS affected_schedules
                FROM recurring_occurrences
                WHERE workspace_id=? AND status IN ('failed','cancelled')
                  AND finished_at>=? AND finished_at<=?
                GROUP BY day,outcome_category ORDER BY day,outcome_category
                LIMIT 180""", (workspace_id, since, now)).fetchall()
        patterns = []
        for row in rows:
            category = row["outcome_category"]
            if category not in guidance:
                continue
            count = int(row["occurrences"])
            pattern_id = hashlib.sha256(
                f"{workspace_id}|{row['schedule_id']}|{category}".encode("utf-8")
            ).hexdigest()
            patterns.append({
                "pattern_id": pattern_id,
                "schedule_id": row["schedule_id"],
                "outcome_category": category,
                "occurrences": count,
                "latest_at": int(row["latest_at"]),
                "severity": "high" if count >= 5 else "medium",
                "recommendation": guidance[category],
            })
        return {
            "generated_at": now, "window_days": window_days,
            "minimum_occurrences": min_occurrences,
            "category_totals": tuple({
                "outcome_category": row["outcome_category"],
                "occurrences": int(row["occurrences"]),
                "affected_schedules": int(row["affected_schedules"]),
            } for row in totals if row["outcome_category"] in guidance),
            "daily_trend": tuple({
                "day": row["day"], "outcome_category": row["outcome_category"],
                "occurrences": int(row["occurrences"]),
                "affected_schedules": int(row["affected_schedules"]),
            } for row in daily if row["outcome_category"] in guidance),
            "repeated_patterns": tuple(patterns),
            "automatic_actions_taken": 0,
        }

    def dashboard(self, *, actor: Any, workspace_id: str) -> dict[str, Any]:
        """Return workspace-level operational counts without task inputs or identifiers."""
        self._allowed(actor, workspace_id, "automation:read")
        now = self._now()
        since = max(0, now - 86400)
        with self._connect() as db:
            schedule_rows = db.execute("""SELECT status,COUNT(*) AS total
                FROM recurring_schedules WHERE workspace_id=?
                GROUP BY status""", (workspace_id,)).fetchall()
            occurrence_rows = db.execute("""SELECT status,COUNT(*) AS total
                FROM recurring_occurrences WHERE workspace_id=?
                GROUP BY status""", (workspace_id,)).fetchall()
            health = db.execute("""SELECT
                SUM(CASE WHEN status='active' AND next_run_at<=? THEN 1 ELSE 0 END) AS due_schedules
                FROM recurring_schedules WHERE workspace_id=?""",
                (now, workspace_id)).fetchone()
            recent = db.execute("""SELECT
                SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS succeeded,
                SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN outcome_category='policy_denied' THEN 1 ELSE 0 END) AS policy_denied
                FROM recurring_occurrences
                WHERE workspace_id=? AND finished_at>=?""",
                (workspace_id, since)).fetchone()
            stale = db.execute("""SELECT COUNT(*) AS total FROM recurring_occurrences
                WHERE workspace_id=? AND status='running' AND lease_until<=?""",
                (workspace_id, now)).fetchone()["total"]
        schedules = {key: 0 for key in ("active", "paused", "deleted")}
        schedules.update({row["status"]: row["total"] for row in schedule_rows
                          if row["status"] in schedules})
        occurrences = {key: 0 for key in ("queued", "running", "succeeded", "failed", "cancelled")}
        occurrences.update({row["status"]: row["total"] for row in occurrence_rows
                            if row["status"] in occurrences})
        return {
            "generated_at": now,
            "schedules": schedules,
            "occurrences": occurrences,
            "due_schedules": int(health["due_schedules"] or 0),
            "stale_running": int(stale or 0),
            "last_24_hours": {
                "succeeded": int(recent["succeeded"] or 0),
                "failed": int(recent["failed"] or 0),
                "policy_denied": int(recent["policy_denied"] or 0),
            },
        }

    def list_audit(self, *, actor: Any, workspace_id: str,
                   limit: int = 100) -> tuple[dict[str, Any], ...]:
        self._allowed(actor, workspace_id, "workspace:audit:read")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("invalid_limit")
        with self._connect() as db:
            rows = db.execute("""SELECT event_id,schedule_id,actor_id,action,created_at
                FROM recurring_schedule_audit WHERE workspace_id=?
                ORDER BY created_at DESC,event_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return tuple(dict(row) for row in rows)
