"""Durable state store for bounded workflow runs.

This module persists workflow definitions and lifecycle metadata only. It does
not schedule work, execute handlers, or automatically replay interrupted runs.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from core.sqlite_file_security import prepare_private_sqlite_path
import secrets
import sqlite3
from typing import Any, Callable


class WorkflowStoreError(RuntimeError):
    """Base error for workflow persistence operations."""


class WorkflowConflict(WorkflowStoreError):
    """Raised for idempotency-key payload mismatch or stale versions."""


class WorkflowTransitionError(WorkflowStoreError):
    """Raised when a workflow lifecycle transition is invalid."""


_STATES = frozenset({
    "queued", "running", "waiting_approval", "succeeded", "failed",
    "cancelled", "interrupted",
})
_TERMINAL = frozenset({"succeeded", "cancelled", "interrupted"})
_TRANSITIONS = {
    "queued": frozenset({"running", "cancelled"}),
    "running": frozenset({"waiting_approval", "succeeded", "failed", "cancelled", "interrupted"}),
    "waiting_approval": frozenset({"queued", "cancelled"}),
    "failed": frozenset({"queued", "cancelled"}),
    "succeeded": frozenset(),
    "cancelled": frozenset(),
    "interrupted": frozenset(),
}
_MAX_DEFINITION_BYTES = 32 * 1024
_MAX_RESULT_BYTES = 16 * 1024
_MAX_KEY_CHARS = 200
_MAX_NAME_CHARS = 100
_MAX_STEPS = 20


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bounded_json(value: Any, limit: int, field: str) -> str:
    # Validate exact JSON-native types, finite numeric values, UTF-8 text,
    # structural depth/node limits and cycles before serialization. This is
    # shared with the bounded specialist-result contract.
    from core.agent_results import validate_agent_result

    try:
        validated = validate_agent_result(value)
        encoded = json.dumps(
            validated, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        encoded_bytes = encoded.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise ValueError(f"{field} must be strict bounded JSON.") from exc
    if len(encoded_bytes) > limit:
        raise ValueError(f"{field} exceeds the {limit}-byte limit.")
    return encoded


@dataclass(frozen=True)
class WorkflowRun:
    run_id: str
    idempotency_key: str
    workflow_name: str
    definition: list[dict[str, Any]]
    state: str
    result: dict[str, Any] | list[Any] | None
    error_code: str | None
    created_at: str
    updated_at: str
    version: int
    attempts: int
    lease_owner: str | None
    lease_expires_at: str | None
    lease_generation: str | None
    approved_by: str | None
    approved_at: str | None
    approved_session_hash: str | None
    owner_hash: str | None
    approval_id: str | None = None


class WorkflowRunStore:
    """SQLite lifecycle journal with idempotent creation and compare-and-swap updates."""

    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path.")
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    request_digest TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    definition_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    result_json TEXT,
                    error_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    lease_generation TEXT,
                    approval_id TEXT,
                    approved_by TEXT,
                    approved_at TEXT,
                    approval_digest TEXT,
                    approved_session_hash TEXT,
                    owner_hash TEXT
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(workflow_runs)")}
            for column in ("approved_by", "approved_at", "approval_digest", "approved_session_hash", "owner_hash", "lease_generation", "approval_id"):
                if column not in columns:
                    db.execute("ALTER TABLE workflow_runs ADD COLUMN " + column + " TEXT")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_runs_approval_id "
                "ON workflow_runs(approval_id) WHERE approval_id IS NOT NULL"
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_workflow_runs_owner_created ON workflow_runs(owner_hash, created_at, run_id)")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_runs_state_updated "
                "ON workflow_runs(state, updated_at)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_runs_lease "
                "ON workflow_runs(state, lease_expires_at)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS learning_reconciliation_cursors (
                    owner_hash TEXT PRIMARY KEY,
                    last_event_id INTEGER NOT NULL DEFAULT 0 CHECK(last_event_id >= 0),
                    updated_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS task_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(task_id, sequence),
                    FOREIGN KEY(task_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_task_events_task_sequence "
                "ON task_events(task_id, sequence)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS task_handoff_acceptances (
                    task_id TEXT NOT NULL,
                    handoff_sequence INTEGER NOT NULL,
                    accepted_at TEXT NOT NULL,
                    PRIMARY KEY(task_id, handoff_sequence),
                    FOREIGN KEY(task_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_task_handoff_acceptances_task "
                "ON task_handoff_acceptances(task_id, accepted_at)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS task_handoff_outbox (
                    dispatch_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    handoff_sequence INTEGER NOT NULL,
                    owner_hash TEXT NOT NULL,
                    dispatch_key TEXT NOT NULL UNIQUE,
                    target_worker TEXT NOT NULL,
                    data_scope TEXT NOT NULL,
                    handoff_payload_json TEXT NOT NULL,
                    activation_version TEXT NOT NULL,
                    activation_digest TEXT NOT NULL,
                    activation_activated_at TEXT NOT NULL,
                    activation_id TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('reserved', 'delivered', 'started', 'uncertain', 'completed', 'cancelled')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(task_id, handoff_sequence),
                    FOREIGN KEY(task_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE
                )
            """)
            outbox_columns = {
                row["name"] for row in db.execute(
                    "PRAGMA table_info(task_handoff_outbox)"
                ).fetchall()
            }
            for column, declaration in (
                ("claim_token", "TEXT"),
                ("claimed_by", "TEXT"),
                ("claim_expires_at", "TEXT"),
                ("claim_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("expires_at", "TEXT"),
            ):
                if column not in outbox_columns:
                    db.execute(
                        "ALTER TABLE task_handoff_outbox ADD COLUMN "
                        + column + " " + declaration
                    )
            # Backfill normalized handoff deadlines. Invalid legacy payloads
            # remain NULL and are cancelled by the claim path (fail closed).
            legacy_outbox = db.execute(
                "SELECT dispatch_id, handoff_payload_json FROM task_handoff_outbox "
                "WHERE expires_at IS NULL"
            ).fetchall()
            for legacy in legacy_outbox:
                try:
                    legacy_payload = json.loads(legacy["handoff_payload_json"])
                    parsed_expiry = datetime.fromisoformat(legacy_payload.get("expires_at"))
                    if parsed_expiry.tzinfo is None or parsed_expiry.utcoffset() is None:
                        continue
                    normalized_expiry = parsed_expiry.astimezone(timezone.utc).isoformat()
                except (TypeError, ValueError, AttributeError):
                    continue
                db.execute(
                    "UPDATE task_handoff_outbox SET expires_at=? WHERE dispatch_id=?",
                    (normalized_expiry, legacy["dispatch_id"]),
                )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_handoff_outbox_owner_state "
                "ON task_handoff_outbox(owner_hash, state, dispatch_id)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS task_handoff_inbox (
                    inbox_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dispatch_key TEXT NOT NULL UNIQUE,
                    owner_hash TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    handoff_sequence INTEGER NOT NULL,
                    target_worker TEXT NOT NULL,
                    recipient_device_id TEXT NOT NULL,
                    data_scope TEXT NOT NULL,
                    handoff_payload_json TEXT NOT NULL,
                    activation_version TEXT NOT NULL,
                    activation_digest TEXT NOT NULL,
                    activation_activated_at TEXT NOT NULL,
                    activation_id TEXT NOT NULL,
                    delivered_at TEXT NOT NULL,
                    FOREIGN KEY(task_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_handoff_inbox_owner_target "
                "ON task_handoff_inbox(owner_hash, target_worker, inbox_id)"
            )
            inbox_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(task_handoff_inbox)")
            }
            for column, declaration in (
                ("recipient_state", "TEXT NOT NULL DEFAULT 'delivered'"),
                ("claim_token", "TEXT"),
                ("claimed_by", "TEXT"),
                ("claim_expires_at", "TEXT"),
                ("claim_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("started_by", "TEXT"),
                ("execution_state", "TEXT NOT NULL DEFAULT 'not_started'"),
                ("execution_token_hash", "TEXT"),
                ("execution_claimant", "TEXT"),
                ("execution_lease_expires_at", "TEXT"),
                ("execution_started_at", "TEXT"),
                ("execution_outcome", "TEXT"),
                ("execution_result_sha256", "TEXT"),
                ("execution_completed_at", "TEXT"),
            ):
                if column not in inbox_columns:
                    db.execute(
                        "ALTER TABLE task_handoff_inbox ADD COLUMN "
                        + column + " " + declaration
                    )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_handoff_inbox_claim "
                "ON task_handoff_inbox(owner_hash, recipient_device_id, recipient_state, inbox_id)"
            )
            # Backfill the uniqueness fence from any accepted events written by
            # an earlier version before this indexed table existed.
            legacy_acceptances = db.execute(
                "SELECT task_id, payload_json, created_at FROM task_events "
                "WHERE kind='task.handoff.accepted'"
            ).fetchall()
            for accepted_event in legacy_acceptances:
                try:
                    accepted_payload = json.loads(accepted_event["payload_json"])
                    handoff_sequence = accepted_payload.get("handoff_sequence")
                except (TypeError, ValueError):
                    continue
                if type(handoff_sequence) is int and handoff_sequence > 0:
                    db.execute(
                        "INSERT OR IGNORE INTO task_handoff_acceptances "
                        "(task_id, handoff_sequence, accepted_at) VALUES (?, ?, ?)",
                        (accepted_event["task_id"], handoff_sequence, accepted_event["created_at"]),
                    )

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str) or not name.strip() or len(name) > _MAX_NAME_CHARS or "\x00" in name:
            raise ValueError("workflow_name must be non-empty text of at most 100 characters.")
        return name.strip()

    @staticmethod
    def _validate_definition(definition: Any) -> list[dict[str, Any]]:
        if not isinstance(definition, (list, tuple)) or not 1 <= len(definition) <= _MAX_STEPS:
            raise ValueError("definition must contain 1-20 steps.")
        from automation.workflow_engine import WorkflowEngine
        validated = [WorkflowEngine._validate_step(i, step) for i, step in enumerate(definition)]
        names = [step[0] for step in validated]
        if len(set(names)) != len(names):
            raise ValueError("workflow step names must be unique.")
        canonical = [
            {"name": name, "action": action, "argument": argument, "requires_approval": approval}
            for name, action, argument, approval in validated
        ]
        _bounded_json(canonical, _MAX_DEFINITION_BYTES, "definition")
        return canonical

    @staticmethod
    def _row(row: sqlite3.Row) -> WorkflowRun:
        return WorkflowRun(
            run_id=row["run_id"],
            idempotency_key=row["idempotency_key"],
            workflow_name=row["workflow_name"],
            definition=json.loads(row["definition_json"]),
            state=row["state"],
            result=json.loads(row["result_json"]) if row["result_json"] is not None else None,
            error_code=row["error_code"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            version=row["version"],
            attempts=row["attempts"],
            lease_owner=row["lease_owner"],
            lease_expires_at=row["lease_expires_at"],
            lease_generation=row["lease_generation"],
            approval_id=row["approval_id"],
            approved_by=row["approved_by"],
            approved_at=row["approved_at"],
            approved_session_hash=row["approved_session_hash"],
            owner_hash=row["owner_hash"],
        )

    def create(self, *, idempotency_key: str, workflow_name: str, definition: list[dict[str, Any]], owner_hash: str | None = None) -> WorkflowRun:
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key.strip()
            or len(idempotency_key) > _MAX_KEY_CHARS
            or "\x00" in idempotency_key
        ):
            raise ValueError("idempotency_key must be non-empty text of at most 200 characters.")
        key = idempotency_key.strip()
        if owner_hash is not None and (not isinstance(owner_hash, str) or len(owner_hash) != 64 or any(ch not in "0123456789abcdef" for ch in owner_hash)):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        name = self._validate_name(workflow_name)
        canonical = self._validate_definition(definition)
        definition_json = _bounded_json(canonical, _MAX_DEFINITION_BYTES, "definition")
        digest = hashlib.sha256(
            (name + "\n" + definition_json).encode("utf-8")
        ).hexdigest()
        now = _now()
        with self._connect() as db:
            # Serialize the read-before-insert path so concurrent retries with
            # the same key return the same run instead of leaking IntegrityError.
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM workflow_runs WHERE idempotency_key=?", (key,)
            ).fetchone()
            if existing:
                if existing["request_digest"] != digest or existing["owner_hash"] != owner_hash:
                    raise WorkflowConflict("idempotency key was already used for a different workflow or owner.")
                return self._row(existing)
            run_id = secrets.token_urlsafe(18)
            db.execute("""
                INSERT INTO workflow_runs (
                    run_id, idempotency_key, request_digest, workflow_name,
                    definition_json, state, created_at, updated_at, owner_hash
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)
            """, (run_id, key, digest, name, definition_json, now, now, owner_hash))
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    @staticmethod
    def _requires_approval(definition: list[dict[str, Any]]) -> bool:
        return any(step.get("requires_approval", True) is True for step in definition)

    def approve(self, run_id: str, *, actor_id: str, session_id: str, expected_version: int) -> WorkflowRun:
        """Persist approval for this exact definition; caller must authenticate actor_id."""
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 512 or chr(0) in session_id:
            raise ValueError("session_id must be non-empty bounded text.")
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        approval_id = secrets.token_urlsafe(24)
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before approving.")
            if row["state"] != "queued":
                raise WorkflowTransitionError("only queued workflows can be approved.")
            updated = db.execute("""
                UPDATE workflow_runs SET approval_id=?, approved_by=?, approved_at=?,
                    approval_digest=request_digest, approved_session_hash=?,
                    updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='queued'
            """, (approval_id, actor_id.strip(), now, session_hash, now, run_id, expected_version))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def claim_next(
        self, *, worker_id: str, lease_seconds: int = 60,
        owner_id: str | None = None,
        allowed_run_ids: tuple[str, ...] | None = None,
    ) -> WorkflowRun | None:
        """Atomically claim the oldest queued run; never steals or replays running work."""
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        if allowed_run_ids is not None:
            if not isinstance(allowed_run_ids, tuple) or len(allowed_run_ids) > 100:
                raise ValueError("allowed_run_ids must be a tuple of at most 100 task IDs.")
            if any(
                not isinstance(item, str) or not item.strip()
                or len(item) > 200 or "\x00" in item
                for item in allowed_run_ids
            ):
                raise ValueError("allowed_run_ids contains an invalid task ID.")
            if len(set(allowed_run_ids)) != len(allowed_run_ids):
                raise ValueError("allowed_run_ids must not contain duplicates.")
            if not allowed_run_ids:
                return None
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        lease_generation = secrets.token_urlsafe(24)
        with self._connect() as db:
            # Serialize selection and claim so concurrent workers cannot claim
            # the same queued run.
            db.execute("BEGIN IMMEDIATE")
            owner_clause = ""
            parameters: list[str] = []
            if owner_id is not None:
                owner_clause = " AND owner_hash=?"
                parameters.append(self.owner_digest(owner_id))
            run_clause = ""
            if allowed_run_ids is not None:
                run_clause = " AND run_id IN (" + ",".join("?" for _ in allowed_run_ids) + ")"
                parameters.extend(allowed_run_ids)
            rows = db.execute(
                "SELECT * FROM workflow_runs WHERE state='queued'"
                + owner_clause + run_clause
                + " ORDER BY created_at, run_id LIMIT 100",
                tuple(parameters),
            ).fetchall()
            row = next((
                candidate for candidate in rows
                if not self._requires_approval(json.loads(candidate["definition_json"]))
                or (
                    candidate["approved_by"] and candidate["approved_at"]
                    and candidate["approved_session_hash"]
                    and candidate["approval_digest"] == candidate["request_digest"]
                )
            ), None)
            if row is None:
                return None
            updated = db.execute("""
                UPDATE workflow_runs SET state='running', updated_at=?,
                    version=version+1, attempts=attempts+1, lease_owner=?,
                    lease_expires_at=?, lease_generation=?
                WHERE run_id=? AND version=? AND state='queued'
            """, (now, worker_id.strip(), lease_expires, lease_generation, row["run_id"], row["version"]))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run was claimed concurrently.")
            claimed = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (row["run_id"],)
            ).fetchone()
            return self._row(claimed)

    def renew_lease(
        self, run_id: str, *, worker_id: str, expected_version: int,
        lease_seconds: int = 60,
        expected_lease_generation: str | None = None,
        delegation_fence: Callable[[Any], None] | None = None,
    ) -> WorkflowRun:
        """Renew only the active worker's unexpired lease using compare-and-swap."""
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        lease_generation = secrets.token_urlsafe(24)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if delegation_fence is not None:
                delegation_fence(db)
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            if row["state"] != "running" or row["lease_owner"] != worker_id:
                raise WorkflowTransitionError("only the current worker may renew a running lease.")
            if row["version"] != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before renewing.")
            if not row["lease_expires_at"] or row["lease_expires_at"] < now:
                raise WorkflowConflict("expired workflow lease cannot be renewed.")
            updated = db.execute("""
                UPDATE workflow_runs SET lease_expires_at=?, lease_generation=?, updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='running'
                    AND lease_owner=? AND lease_expires_at>=?
                    AND (? IS NULL OR lease_generation=?)
            """, (lease_expires, lease_generation, now, run_id, expected_version, worker_id, now,
                  expected_lease_generation, expected_lease_generation))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow lease changed concurrently or expired.")
            renewed = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            return self._row(renewed)

    def get(self, run_id: str) -> WorkflowRun | None:
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be non-empty text.")
        with self._connect() as db:
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            return self._row(row) if row else None

    @staticmethod
    def owner_digest(owner_id: str) -> str:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
            raise ValueError("owner_id must be non-empty bounded text.")
        return hashlib.sha256(owner_id.strip().encode("utf-8")).hexdigest()

    def get_for_owner(self, run_id: str, *, owner_id: str) -> WorkflowRun | None:
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be non-empty text.")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                (run_id, self.owner_digest(owner_id)),
            ).fetchone()
            return self._row(row) if row else None

    def list_for_owner(self, *, owner_id: str, state: str | None = None,
                       limit: int = 50) -> list[WorkflowRun]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if state is not None and state not in _STATES:
            raise ValueError("Unknown workflow state.")
        digest = self.owner_digest(owner_id)
        with self._connect() as db:
            if state is None:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE owner_hash=? ORDER BY created_at DESC LIMIT ?",
                    (digest, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE owner_hash=? AND state=? ORDER BY created_at DESC LIMIT ?",
                    (digest, state, limit),
                ).fetchall()
            return [self._row(row) for row in rows]

    def list_runs(self, *, state: str | None = None, limit: int = 50) -> list[WorkflowRun]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if state is not None and state not in _STATES:
            raise ValueError("Unknown workflow state.")
        with self._connect() as db:
            if state is None:
                rows = db.execute(
                    "SELECT * FROM workflow_runs ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state=? ORDER BY created_at DESC LIMIT ?",
                    (state, limit),
                ).fetchall()
            return [self._row(row) for row in rows]

    def list_queued_approved_by_session(
        self, session_hash: str, *, limit: int = 100,
        after: tuple[str, str] | None = None,
    ) -> list[WorkflowRun]:
        """Page queued tasks approved by one exact session without exposing other tasks."""
        if not isinstance(session_hash, str) or len(session_hash) != 64 or any(
            char not in "0123456789abcdef" for char in session_hash
        ):
            raise ValueError("session_hash must be a lowercase SHA-256 digest.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if after is not None and (
            not isinstance(after, tuple) or len(after) != 2
            or not all(isinstance(value, str) and value for value in after)
        ):
            raise ValueError("after must be a (created_at, run_id) cursor.")
        with self._connect() as db:
            if after is None:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state='queued' "
                    "AND approved_session_hash=? AND approved_by IS NOT NULL "
                    "ORDER BY created_at, run_id LIMIT ?",
                    (session_hash, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state='queued' "
                    "AND approved_session_hash=? AND approved_by IS NOT NULL "
                    "AND (created_at>? OR (created_at=? AND run_id>?)) "
                    "ORDER BY created_at, run_id LIMIT ?",
                    (session_hash, after[0], after[0], after[1], limit),
                ).fetchall()
            return [self._row(row) for row in rows]

    def transition(
        self,
        run_id: str,
        *,
        expected_version: int,
        to_state: str,
        result: dict[str, Any] | list[Any] | None = None,
        error_code: str | None = None,
        lease_owner: str | None = None,
        lease_seconds: int = 60,
    ) -> WorkflowRun:
        if to_state not in _STATES:
            raise ValueError("Unknown workflow state.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        if error_code is not None and (
            not isinstance(error_code, str) or not error_code or len(error_code) > 100
            or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for ch in error_code)
        ):
            raise ValueError("error_code must be a bounded machine-readable code.")
        result_json = None if result is None else _bounded_json(result, _MAX_RESULT_BYTES, "result")
        if to_state == "running":
            if not isinstance(lease_owner, str) or not lease_owner.strip() or len(lease_owner) > 200:
                raise ValueError("running state requires a lease_owner.")
        else:
            lease_owner = None

        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat() if to_state == "running" else None
        lease_generation = secrets.token_urlsafe(24) if to_state == "running" else None
        with self._connect() as db:
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            current = self._row(row)
            if current.version != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before updating.")
            if to_state == "running" and self._requires_approval(current.definition):
                if not (
                    row["approved_by"] and row["approved_at"]
                    and row["approved_session_hash"]
                    and row["approval_digest"] == row["request_digest"]
                ):
                    raise WorkflowTransitionError("workflow requires explicit approval before execution.")
            if to_state not in _TRANSITIONS[current.state]:
                raise WorkflowTransitionError(f"transition {current.state!r} -> {to_state!r} is not allowed.")
            attempts = current.attempts + (1 if to_state == "running" else 0)
            updated = db.execute("""
                UPDATE workflow_runs SET state=?, result_json=?, error_code=?,
                    updated_at=?, version=version+1, attempts=?, lease_owner=?,
                    lease_expires_at=?, lease_generation=?
                WHERE run_id=? AND version=?
            """, (
                to_state, result_json, error_code, now, attempts, lease_owner,
                lease_expires, lease_generation, run_id, expected_version
            ))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def mark_expired_running_as_interrupted(self, *, now: datetime | None = None, limit: int = 50) -> list[WorkflowRun]:
        """Mark expired leases interrupted; never automatically replay side effects."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None:
            raise ValueError("now must be timezone-aware.")
        cutoff = current_time.astimezone(timezone.utc).isoformat()
        changed: list[WorkflowRun] = []
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM workflow_runs
                WHERE state='running' AND lease_expires_at IS NOT NULL
                    AND lease_expires_at < ?
                ORDER BY lease_expires_at LIMIT ?
            """, (cutoff, limit)).fetchall()
            for row in rows:
                updated = db.execute("""
                    UPDATE workflow_runs SET state='interrupted', error_code='lease_expired',
                        updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL
                    WHERE run_id=? AND version=? AND state='running'
                """, (cutoff, row["run_id"], row["version"]))
                if updated.rowcount == 1:
                    changed_row = db.execute(
                        "SELECT * FROM workflow_runs WHERE run_id=?", (row["run_id"],)
                    ).fetchone()
                    changed.append(self._row(changed_row))
        return changed


    @staticmethod
    def _append_task_event_in_transaction(
        db: sqlite3.Connection, task_id: str, *, kind: str, actor_id: str,
        payload: dict[str, Any], expected_version: int, now: str,
    ):
        """Insert one event and advance its task version inside the caller's transaction."""
        from automation.task_runtime import TaskEvent, _EVENT_KINDS
        if kind not in _EVENT_KINDS:
            raise ValueError("Unknown task event kind.")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if not isinstance(payload, dict):
            raise ValueError("task event payload must be an object.")
        payload_json = _bounded_json(payload, 8 * 1024, "task event payload")
        row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError("task not found.")
        if row["version"] != expected_version:
            raise WorkflowConflict("task version changed; reload before appending an event.")
        if row["state"] in _TERMINAL:
            expected_terminal_event = {
                "succeeded": "task.completed", "failed": "task.failed",
                "cancelled": "task.cancelled", "interrupted": "task.interrupted",
            }.get(row["state"])
            if kind != expected_terminal_event:
                raise WorkflowTransitionError("cannot append events to a terminal task.")
            prior_terminal = db.execute(
                "SELECT 1 FROM task_events WHERE task_id=? AND kind IN "
                "('task.completed', 'task.failed', 'task.cancelled', 'task.interrupted') LIMIT 1",
                (task_id,),
            ).fetchone()
            if prior_terminal:
                raise WorkflowTransitionError("terminal event has already been recorded.")
        updated = db.execute(
            "UPDATE workflow_runs SET updated_at=?, version=version+1 WHERE run_id=? AND version=?",
            (now, task_id, expected_version),
        )
        if updated.rowcount != 1:
            raise WorkflowConflict("task changed concurrently.")
        sequence = db.execute(
            "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
            (task_id,),
        ).fetchone()[0]
        cursor = db.execute(
            "INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, sequence, kind, actor_id.strip(), payload_json, now),
        )
        return TaskEvent(cursor.lastrowid, task_id, sequence, kind, actor_id.strip(),
                         json.loads(payload_json), now)

    def approve_with_event(
        self, run_id: str, *, actor_id: str, session_id: str, expected_version: int,
    ) -> WorkflowRun:
        """Commit session approval and its audit event as one SQLite transaction."""
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 512 or chr(0) in session_id:
            raise ValueError("session_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        approval_id = secrets.token_urlsafe(24)
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before approving.")
            if row["state"] != "queued":
                raise WorkflowTransitionError("only queued workflows can be approved.")
            updated = db.execute("""
                UPDATE workflow_runs SET approval_id=?, approved_by=?, approved_at=?,
                    approval_digest=request_digest, approved_session_hash=?,
                    updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='queued'
            """, (approval_id, actor_id.strip(), now, session_hash, now, run_id, expected_version))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            self._append_task_event_in_transaction(
                db, run_id, kind="task.approved", actor_id=actor_id,
                payload={"state_version": expected_version + 1},
                expected_version=expected_version + 1, now=now,
            )
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def recover_expired_with_events(
        self, *, actor_id: str, limit: int = 50,
        owner_id: str | None = None,
    ) -> list[WorkflowRun]:
        """Atomically interrupt expired leases and append their audit events."""
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        changed: list[WorkflowRun] = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if owner_id is None:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state='running' "
                    "AND lease_expires_at IS NOT NULL AND lease_expires_at < ? "
                    "ORDER BY lease_expires_at LIMIT ?",
                    (now, limit),
                ).fetchall()
            else:
                owner_hash = self.owner_digest(owner_id)
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state='running' "
                    "AND owner_hash=? AND lease_expires_at IS NOT NULL "
                    "AND lease_expires_at < ? ORDER BY lease_expires_at LIMIT ?",
                    (owner_hash, now, limit),
                ).fetchall()
            for row in rows:
                updated = db.execute(
                    "UPDATE workflow_runs SET state='interrupted', error_code='lease_expired', "
                    "updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL "
                    "WHERE run_id=? AND version=? AND state='running'",
                    (now, row["run_id"], row["version"]),
                )
                if updated.rowcount != 1:
                    continue
                self._append_task_event_in_transaction(
                    db, row["run_id"], kind="task.interrupted", actor_id=actor_id,
                    payload={"state": "interrupted", "error_code": "lease_expired",
                             "automatic_replay": False, "state_version": row["version"] + 1},
                    expected_version=row["version"] + 1, now=now,
                )
                changed_row = db.execute(
                    "SELECT * FROM workflow_runs WHERE run_id=?", (row["run_id"],)
                ).fetchone()
                changed.append(self._row(changed_row))
        return changed

    def transition_with_event(
        self, run_id: str, *, expected_version: int, to_state: str,
        event_kind: str, actor_id: str, event_payload: dict[str, Any],
        result: dict[str, Any] | list[Any] | None = None,
        error_code: str | None = None,
        expected_lease_owner: str | None = None,
        expected_lease_generation: str | None = None,
        delegation_fence: Callable[[Any], None] | None = None,
    ) -> WorkflowRun:
        """Commit a state transition and its audit event atomically."""
        if to_state not in _STATES:
            raise ValueError("Unknown workflow state.")
        terminal_events = {
            "succeeded": "task.completed", "failed": "task.failed",
            "cancelled": "task.cancelled", "interrupted": "task.interrupted",
        }
        expected_event = terminal_events.get(to_state)
        if (expected_event is not None and event_kind != expected_event) or (
            expected_event is None and event_kind in terminal_events.values()
        ):
            raise ValueError("event_kind must match the resulting terminal state.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if error_code is not None and (
            not isinstance(error_code, str) or not error_code or len(error_code) > 100
            or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for ch in error_code)
        ):
            raise ValueError("error_code must be a bounded machine-readable code.")
        result_json = None if result is None else _bounded_json(result, _MAX_RESULT_BYTES, "result")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if delegation_fence is not None:
                delegation_fence(db)
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            current = self._row(row)
            if current.version != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before updating.")
            if expected_lease_owner is not None:
                if (current.state != "running" or current.lease_owner != expected_lease_owner
                        or not current.lease_expires_at or current.lease_expires_at < now):
                    raise WorkflowConflict("worker lease is no longer active.")
                if expected_lease_generation is not None and current.lease_generation != expected_lease_generation:
                    raise WorkflowConflict("worker lease generation changed.")
            if to_state == "running" and self._requires_approval(current.definition):
                if not (row["approved_by"] and row["approved_at"] and row["approved_session_hash"]
                        and row["approval_digest"] == row["request_digest"]):
                    raise WorkflowTransitionError("workflow requires explicit approval before execution.")
            if to_state not in _TRANSITIONS[current.state]:
                raise WorkflowTransitionError(f"transition {current.state!r} -> {to_state!r} is not allowed.")
            updated = db.execute("""
                UPDATE workflow_runs SET state=?, result_json=?, error_code=?,
                    updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL,
                    lease_generation=NULL
                WHERE run_id=? AND version=?
            """, (to_state, result_json, error_code, now, run_id, expected_version))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            self._append_task_event_in_transaction(
                db, run_id, kind=event_kind, actor_id=actor_id,
                payload=event_payload, expected_version=expected_version + 1, now=now,
            )
            if to_state in _TERMINAL or to_state == "failed":
                # A handoff reservation cannot outlive the source task's
                # ability to continue. Cancel only undispatched reservations;
                # delivered/started/uncertain work needs explicit reconciliation.
                db.execute(
                    "UPDATE task_handoff_outbox SET state='cancelled', claim_token=NULL, "
                    "claimed_by=NULL, claim_expires_at=NULL, updated_at=? "
                    "WHERE task_id=? AND state='reserved'",
                    (now, run_id),
                )
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def append_task_event(
        self, task_id: str, *, kind: str, actor_id: str,
        payload: dict[str, Any], expected_version: int,
        expected_lease_owner: str | None = None,
        expected_lease_generation: str | None = None,
        delegation_fence: Callable[[Any], None] | None = None,
        unique_handoff_sequence: int | None = None,
    ):
        """Atomically append a bounded task event and increment the task version.

        When supplied, the lease owner and expiry are rechecked inside this same
        transaction so progress/artifact events cannot race lease expiry or reclaim.
        """
        from automation.task_runtime import TaskEvent, _EVENT_KINDS
        if kind not in _EVENT_KINDS:
            raise ValueError("Unknown task event kind.")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if not isinstance(payload, dict):
            raise ValueError("task event payload must be an object.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if kind == "task.handoff.accepted" and unique_handoff_sequence is None:
            raise WorkflowTransitionError(
                "handoff acceptance must use the durable one-time acceptance fence."
            )
        if kind == "task.handoff.accepted" and (
            not isinstance(expected_lease_owner, str) or not expected_lease_owner.strip()
            or not isinstance(expected_lease_generation, str) or not expected_lease_generation.strip()
        ):
            raise WorkflowTransitionError(
                "handoff acceptance must be bound to the current worker lease owner and generation."
            )
        if unique_handoff_sequence is not None and (
            kind != "task.handoff.accepted" or type(unique_handoff_sequence) is not int
            or unique_handoff_sequence < 1
        ):
            raise ValueError("unique_handoff_sequence is valid only for a positive handoff acceptance sequence.")
        payload_json = _bounded_json(payload, 8 * 1024, "task event payload")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if delegation_fence is not None:
                delegation_fence(db)
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError("task not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("task version changed; reload before appending an event.")
            if expected_lease_owner is not None:
                if (not isinstance(expected_lease_owner, str) or not expected_lease_owner.strip()
                        or row["state"] != "running" or row["lease_owner"] != expected_lease_owner):
                    raise WorkflowConflict("worker lease is no longer owned by this worker.")
                try:
                    lease_expiry = datetime.fromisoformat(row["lease_expires_at"] or "")
                except (TypeError, ValueError):
                    raise WorkflowConflict("worker lease expiry is invalid.") from None
                if lease_expiry.tzinfo is None or lease_expiry <= datetime.now(timezone.utc):
                    raise WorkflowConflict("worker lease has expired.")
                if expected_lease_generation is not None and row["lease_generation"] != expected_lease_generation:
                    raise WorkflowConflict("worker lease generation changed.")
            if unique_handoff_sequence is not None:
                source = db.execute(
                    "SELECT kind, payload_json FROM task_events WHERE task_id=? AND sequence=?",
                    (task_id, unique_handoff_sequence),
                ).fetchone()
                if source is None or source["kind"] != "task.handoff":
                    raise WorkflowTransitionError("handoff source event is missing or invalid.")
                source_payload = json.loads(source["payload_json"])
                if source_payload.get("schema_version") != 1:
                    raise WorkflowTransitionError("handoff source schema version is unsupported.")
                try:
                    source_expiry = datetime.fromisoformat(
                        str(source_payload.get("expires_at", "")).replace("Z", "+00:00")
                    )
                except (TypeError, ValueError):
                    raise WorkflowTransitionError("handoff source expiry is invalid.") from None
                if source_expiry.tzinfo is None or source_expiry.utcoffset() is None:
                    raise WorkflowTransitionError("handoff source expiry must include a timezone.")
                if source_expiry.astimezone(timezone.utc) <= datetime.now(timezone.utc):
                    raise WorkflowTransitionError("handoff has expired.")
                if (
                    payload.get("handoff_sequence") != unique_handoff_sequence
                    or payload.get("target_worker") != source_payload.get("target_worker")
                ):
                    raise WorkflowTransitionError(
                        "handoff acceptance payload does not match its persisted source event."
                    )
                activation_id = payload.get("activation_id")
                activation_digest = payload.get("activation_digest")
                activation_version = payload.get("activation_version")
                activation_time = payload.get("activation_activated_at")
                if (
                    not isinstance(activation_id, str)
                    or len(activation_id) != 32
                    or any(char not in "0123456789abcdef" for char in activation_id)
                    or not isinstance(activation_digest, str)
                    or len(activation_digest) != 64
                    or any(char not in "0123456789abcdef" for char in activation_digest)
                    or not isinstance(activation_version, str)
                    or not activation_version
                    or len(activation_version) > 64
                    or not isinstance(activation_time, str)
                    or not activation_time
                    or len(activation_time) > 64
                ):
                    raise WorkflowTransitionError(
                        "handoff acceptance must persist a valid specialist activation generation."
                    )
                try:
                    parsed_activation_time = datetime.fromisoformat(
                        activation_time.replace("Z", "+00:00")
                    )
                except ValueError:
                    raise WorkflowTransitionError(
                        "handoff activation timestamp is invalid."
                    ) from None
                if parsed_activation_time.tzinfo is None or parsed_activation_time.utcoffset() is None:
                    raise WorkflowTransitionError(
                        "handoff activation timestamp must include a timezone."
                    )
                try:
                    db.execute(
                        "INSERT INTO task_handoff_acceptances "
                        "(task_id, handoff_sequence, accepted_at) VALUES (?, ?, ?)",
                        (task_id, unique_handoff_sequence, now),
                    )
                except sqlite3.IntegrityError:
                    raise WorkflowConflict("handoff has already been accepted.") from None
            if row["state"] in _TERMINAL:
                expected_terminal_event = {
                    "succeeded": "task.completed",
                    "failed": "task.failed",
                    "cancelled": "task.cancelled",
                    "interrupted": "task.interrupted",
                }.get(row["state"])
                if kind != expected_terminal_event:
                    raise WorkflowTransitionError("cannot append events to a terminal task.")
                prior_terminal = db.execute(
                    "SELECT 1 FROM task_events WHERE task_id=? AND kind IN "
                    "('task.completed', 'task.failed', 'task.cancelled', 'task.interrupted') LIMIT 1",
                    (task_id,),
                ).fetchone()
                if prior_terminal:
                    raise WorkflowTransitionError("terminal event has already been recorded.")
            updated = db.execute(
                "UPDATE workflow_runs SET updated_at=?, version=version+1 WHERE run_id=? AND version=?",
                (now, task_id, expected_version),
            )
            if updated.rowcount != 1:
                raise WorkflowConflict("task changed concurrently.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
                (task_id,),
            ).fetchone()[0]
            cursor = db.execute(
                "INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, sequence, kind, actor_id.strip(), payload_json, now),
            )
            if kind == "task.handoff.accepted":
                # Reserve a durable outbox record in the same transaction as
                # acceptance. This is not delivery or execution: consumers must
                # separately verify placement and transition the dispatch state.
                source_payload = json.loads(source["payload_json"])
                dispatch_key = hashlib.sha256(
                    (task_id + ":" + str(unique_handoff_sequence)).encode("utf-8")
                ).hexdigest()
                db.execute(
                    "INSERT INTO task_handoff_outbox ("
                    "task_id, handoff_sequence, owner_hash, dispatch_key, target_worker, "
                    "data_scope, handoff_payload_json, activation_version, activation_digest, "
                    "activation_activated_at, activation_id, state, created_at, updated_at, expires_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?)",
                    (
                        task_id, unique_handoff_sequence, row["owner_hash"], dispatch_key,
                        source_payload["target_worker"], source_payload["data_scope"],
                        _bounded_json(source_payload, 8 * 1024, "handoff outbox payload"),
                        payload["activation_version"], payload["activation_digest"],
                        payload["activation_activated_at"], payload["activation_id"], now, now,
                        source_payload["expires_at"],
                    ),
                )
            return TaskEvent(cursor.lastrowid, task_id, sequence, kind, actor_id.strip(),
                             json.loads(payload_json), now)

    def get_handoff_dispatch(self, *, owner_hash: str, dispatch_id: int):
        """Read one dispatch reservation by its authenticated owner namespace."""
        if (
            not isinstance(owner_hash, str) or len(owner_hash) != 64
            or any(char not in "0123456789abcdef" for char in owner_hash)
        ):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(dispatch_id) is not int or dispatch_id < 1:
            raise ValueError("dispatch_id must be a positive integer.")
        with self._connect() as db:
            row = db.execute(
                "SELECT dispatch_id, task_id, handoff_sequence, dispatch_key, target_worker, "
                "data_scope, handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, state, expires_at "
                "FROM task_handoff_outbox WHERE owner_hash=? AND dispatch_id=?",
                (owner_hash, dispatch_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "dispatch_id": row["dispatch_id"], "task_id": row["task_id"],
            "handoff_sequence": row["handoff_sequence"], "dispatch_key": row["dispatch_key"],
            "target_worker": row["target_worker"], "data_scope": row["data_scope"],
            "handoff_payload": json.loads(row["handoff_payload_json"]),
            "activation_version": row["activation_version"],
            "activation_digest": row["activation_digest"],
            "activation_activated_at": row["activation_activated_at"],
            "activation_id": row["activation_id"], "state": row["state"],
            "expires_at": row["expires_at"],
        }

    def get_handoff_inbox_item(
        self, *, owner_hash: str, inbox_id: int, recipient_device_id: str,
    ) -> dict[str, Any] | None:
        """Read a single inbox item only within its owner and device namespace."""
        if (
            not isinstance(owner_hash, str) or len(owner_hash) != 64
            or any(char not in "0123456789abcdef" for char in owner_hash)
        ):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(inbox_id) is not int or inbox_id < 1:
            raise ValueError("inbox_id must be a positive integer.")
        if (
            not isinstance(recipient_device_id, str) or not recipient_device_id.strip()
            or len(recipient_device_id) > 200 or "\x00" in recipient_device_id
        ):
            raise ValueError("recipient_device_id must be bounded non-empty text.")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM task_handoff_inbox WHERE owner_hash=? AND inbox_id=? "
                "AND recipient_device_id=?",
                (owner_hash, inbox_id, recipient_device_id.strip()),
            ).fetchone()
        if row is None:
            return None
        return {
            "inbox_id": row["inbox_id"], "dispatch_key": row["dispatch_key"],
            "task_id": row["task_id"], "handoff_sequence": row["handoff_sequence"],
            "target_worker": row["target_worker"],
            "recipient_device_id": row["recipient_device_id"],
            "data_scope": row["data_scope"],
            "handoff_payload": json.loads(row["handoff_payload_json"]),
            "activation_version": row["activation_version"],
            "activation_digest": row["activation_digest"],
            "activation_activated_at": row["activation_activated_at"],
            "activation_id": row["activation_id"],
            "delivered_at": row["delivered_at"],
            "recipient_state": row["recipient_state"],
            "started_by": row["started_by"],
        }

    def claim_handoff_inbox_item(
        self, *, owner_hash: str, inbox_id: int, recipient_device_id: str,
        claimant_id: str, lease_seconds: int = 60,
    ) -> dict[str, Any] | None:
        """Lease one delivered inbox item to its bound device worker."""
        if (
            not isinstance(owner_hash, str) or len(owner_hash) != 64
            or any(char not in "0123456789abcdef" for char in owner_hash)
        ):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(inbox_id) is not int or inbox_id < 1:
            raise ValueError("inbox_id must be a positive integer.")
        for value, name in ((recipient_device_id, "recipient_device_id"), (claimant_id, "claimant_id")):
            if (
                not isinstance(value, str) or not value.strip()
                or len(value) > 200 or "\x00" in value
            ):
                raise ValueError(f"{name} must be bounded non-empty text.")
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be an integer from 5 to 300.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM task_handoff_inbox WHERE owner_hash=? AND inbox_id=? "
                "AND recipient_device_id=?",
                (owner_hash, inbox_id, recipient_device_id.strip()),
            ).fetchone()
            if row is None:
                return None
            if row["recipient_state"] not in {"delivered", "claimed"}:
                return None
            source_task = db.execute(
                "SELECT state FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                (row["task_id"], owner_hash),
            ).fetchone()
            if source_task is None or source_task["state"] in _TERMINAL:
                db.execute(
                    "UPDATE task_handoff_inbox SET recipient_state='cancelled', "
                    "claim_token=NULL, claimed_by=NULL, claim_expires_at=NULL "
                    "WHERE inbox_id=? AND owner_hash=? AND recipient_state IN ('delivered','claimed')",
                    (inbox_id, owner_hash),
                )
                return None
            if (
                row["recipient_state"] == "claimed"
                and row["claim_expires_at"] and row["claim_expires_at"] > now
            ):
                return None
            try:
                payload = json.loads(row["handoff_payload_json"])
                expiry = datetime.fromisoformat(payload.get("expires_at"))
                valid_expiry = expiry.tzinfo is not None and expiry.utcoffset() is not None
            except (TypeError, ValueError, AttributeError):
                valid_expiry = False
                expiry = now_dt
            if not valid_expiry or expiry.astimezone(timezone.utc) <= now_dt:
                db.execute(
                    "UPDATE task_handoff_inbox SET recipient_state='cancelled', "
                    "claim_token=NULL, claimed_by=NULL, claim_expires_at=NULL "
                    "WHERE inbox_id=? AND owner_hash=?",
                    (inbox_id, owner_hash),
                )
                return None
            token = secrets.token_urlsafe(32)
            updated = db.execute(
                "UPDATE task_handoff_inbox SET recipient_state='claimed', claim_token=?, "
                "claimed_by=?, claim_expires_at=?, claim_attempts=claim_attempts+1 "
                "WHERE inbox_id=? AND owner_hash=? AND recipient_device_id=? "
                "AND recipient_state IN ('delivered','claimed') "
                "AND (claim_token IS NULL OR claim_expires_at IS NULL OR claim_expires_at<=?)",
                (token, claimant_id.strip(), expires, inbox_id, owner_hash,
                 recipient_device_id.strip(), now),
            )
            if updated.rowcount != 1:
                return None
            return {
                "inbox_id": row["inbox_id"], "dispatch_key": row["dispatch_key"],
                "task_id": row["task_id"], "handoff_sequence": row["handoff_sequence"],
                "target_worker": row["target_worker"],
                "recipient_device_id": row["recipient_device_id"],
                "data_scope": row["data_scope"], "handoff_payload": payload,
                "activation_version": row["activation_version"],
                "activation_digest": row["activation_digest"],
                "activation_activated_at": row["activation_activated_at"],
                "activation_id": row["activation_id"], "claim_token": token,
                "claimed_by": claimant_id.strip(), "claim_expires_at": expires,
                "recipient_state": "claimed",
            }

    def renew_handoff_inbox_claim(
        self, *, owner_hash: str, inbox_id: int, recipient_device_id: str,
        claimant_id: str, claim_token: str, lease_seconds: int = 60,
    ) -> str | None:
        """Extend a live recipient claim without reviving expired or terminal work."""
        if not isinstance(owner_hash, str) or len(owner_hash) != 64 or any(c not in "0123456789abcdef" for c in owner_hash):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(inbox_id) is not int or inbox_id < 1:
            raise ValueError("inbox_id must be a positive integer.")
        for value, name in ((recipient_device_id, "recipient_device_id"), (claimant_id, "claimant_id")):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{name} must be bounded non-empty text.")
        if not isinstance(claim_token, str) or not 32 <= len(claim_token) <= 128:
            raise ValueError("claim_token is invalid.")
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be an integer from 5 to 300.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT task_id, handoff_payload_json FROM task_handoff_inbox "
                "WHERE owner_hash=? AND inbox_id=? AND recipient_device_id=? "
                "AND recipient_state='claimed' AND claimed_by=? AND claim_token=? AND claim_expires_at>?",
                (owner_hash, inbox_id, recipient_device_id.strip(), claimant_id.strip(), claim_token, now),
            ).fetchone()
            if row is None:
                return None
            try:
                payload = json.loads(row["handoff_payload_json"])
                expiry = datetime.fromisoformat(payload.get("expires_at"))
                valid_expiry = expiry.tzinfo is not None and expiry.utcoffset() is not None
            except (TypeError, ValueError, AttributeError):
                valid_expiry = False
                expiry = now_dt
            task = db.execute(
                "SELECT state FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                (row["task_id"], owner_hash),
            ).fetchone()
            if not valid_expiry or expiry.astimezone(timezone.utc) <= now_dt or task is None or task["state"] in _TERMINAL:
                db.execute(
                    "UPDATE task_handoff_inbox SET recipient_state='cancelled', claim_token=NULL, "
                    "claimed_by=NULL, claim_expires_at=NULL WHERE owner_hash=? AND inbox_id=? "
                    "AND recipient_state='claimed' AND claimed_by=? AND claim_token=?",
                    (owner_hash, inbox_id, claimant_id.strip(), claim_token),
                )
                return None
            expires = min(expires, expiry.astimezone(timezone.utc).isoformat())
            updated = db.execute(
                "UPDATE task_handoff_inbox SET claim_expires_at=? WHERE owner_hash=? AND inbox_id=? "
                "AND recipient_device_id=? AND recipient_state='claimed' AND claimed_by=? "
                "AND claim_token=? AND claim_expires_at>?",
                (expires, owner_hash, inbox_id, recipient_device_id.strip(), claimant_id.strip(), claim_token, now),
            )
            return expires if updated.rowcount == 1 else None

    def acknowledge_handoff_inbox_start(
        self, *, owner_hash: str, inbox_id: int, recipient_device_id: str,
        claimant_id: str, claim_token: str,
    ) -> bool:
        """Durably acknowledge start under the exact live lease and source deadline."""
        if not isinstance(owner_hash, str) or len(owner_hash) != 64 or any(c not in "0123456789abcdef" for c in owner_hash):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(inbox_id) is not int or inbox_id < 1:
            raise ValueError("inbox_id must be a positive integer.")
        for value, name in ((recipient_device_id, "recipient_device_id"), (claimant_id, "claimant_id")):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{name} must be bounded non-empty text.")
        if not isinstance(claim_token, str) or not 32 <= len(claim_token) <= 128:
            raise ValueError("claim_token is invalid.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT task_id, handoff_payload_json FROM task_handoff_inbox "
                "WHERE owner_hash=? AND inbox_id=? AND recipient_device_id=? "
                "AND recipient_state='claimed' AND claimed_by=? AND claim_token=? AND claim_expires_at>?",
                (owner_hash, inbox_id, recipient_device_id.strip(), claimant_id.strip(), claim_token, now),
            ).fetchone()
            if row is None:
                return False
            try:
                payload = json.loads(row["handoff_payload_json"])
                expiry = datetime.fromisoformat(payload.get("expires_at"))
                valid_expiry = expiry.tzinfo is not None and expiry.utcoffset() is not None
            except (TypeError, ValueError, AttributeError):
                valid_expiry = False
                expiry = now_dt
            if not valid_expiry or expiry.astimezone(timezone.utc) <= now_dt:
                db.execute(
                    "UPDATE task_handoff_inbox SET recipient_state='cancelled', "
                    "claim_token=NULL, claimed_by=NULL, claim_expires_at=NULL "
                    "WHERE owner_hash=? AND inbox_id=? AND recipient_state='claimed'",
                    (owner_hash, inbox_id),
                )
                return False
            task = db.execute(
                "SELECT state FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                (row["task_id"], owner_hash),
            ).fetchone()
            if task is None or task["state"] in _TERMINAL:
                # A source task that has already ended can never start a
                # recipient execution. Cancel the inbox lease in this same
                # transaction so it cannot remain reclaimable until timeout.
                db.execute(
                    "UPDATE task_handoff_inbox SET recipient_state='cancelled', "
                    "claim_token=NULL, claimed_by=NULL, claim_expires_at=NULL "
                    "WHERE owner_hash=? AND inbox_id=? AND recipient_state='claimed' "
                    "AND claimed_by=? AND claim_token=?",
                    (owner_hash, inbox_id, claimant_id.strip(), claim_token),
                )
                return False
            updated = db.execute(
                "UPDATE task_handoff_inbox SET recipient_state='started', started_by=?, "
                "claim_token=NULL, claimed_by=NULL, claim_expires_at=NULL "
                "WHERE owner_hash=? AND inbox_id=? AND recipient_device_id=? "
                "AND recipient_state='claimed' AND claimed_by=? AND claim_token=? AND claim_expires_at>?",
                (claimant_id.strip(), owner_hash, inbox_id, recipient_device_id.strip(), claimant_id.strip(), claim_token, now),
            )
            return updated.rowcount == 1

    def issue_handoff_execution_lease(
        self, *, owner_hash: str, inbox_id: int, recipient_device_id: str,
        claimant_id: str, lease_seconds: int = 60,
    ) -> dict[str, str] | None:
        """Mint one hashed-at-rest execution credential for a started inbox item.

        The credential is returned once. Expired or uncertain executions are not
        silently reissued; recovery requires an explicit reconciliation protocol.
        """
        if not isinstance(owner_hash, str) or len(owner_hash) != 64 or any(c not in "0123456789abcdef" for c in owner_hash):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(inbox_id) is not int or inbox_id < 1:
            raise ValueError("inbox_id must be a positive integer.")
        for value, name in ((recipient_device_id, "recipient_device_id"), (claimant_id, "claimant_id")):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{name} must be bounded non-empty text.")
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be an integer from 5 to 300.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        token = secrets.token_urlsafe(48)
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT task_id, handoff_payload_json, execution_state, started_by FROM task_handoff_inbox "
                "WHERE owner_hash=? AND inbox_id=? AND recipient_device_id=? AND recipient_state='started'",
                (owner_hash, inbox_id, recipient_device_id.strip()),
            ).fetchone()
            if row is None or row["execution_state"] != "not_started" or row["started_by"] != claimant_id.strip():
                return None
            try:
                payload = json.loads(row["handoff_payload_json"])
                expiry = datetime.fromisoformat(payload.get("expires_at"))
                valid_expiry = expiry.tzinfo is not None and expiry.utcoffset() is not None
            except (TypeError, ValueError, AttributeError):
                valid_expiry = False
                expiry = now_dt
            task = db.execute(
                "SELECT state FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                (row["task_id"], owner_hash),
            ).fetchone()
            if not valid_expiry or expiry.astimezone(timezone.utc) <= now_dt or task is None or task["state"] in _TERMINAL:
                db.execute(
                    "UPDATE task_handoff_inbox SET execution_state='uncertain' "
                    "WHERE owner_hash=? AND inbox_id=? AND recipient_state='started' AND execution_state='not_started'",
                    (owner_hash, inbox_id),
                )
                return None
            lease_expiry = min(now_dt + timedelta(seconds=lease_seconds), expiry.astimezone(timezone.utc)).isoformat()
            updated = db.execute(
                "UPDATE task_handoff_inbox SET execution_state='active', execution_token_hash=?, "
                "execution_claimant=?, execution_lease_expires_at=?, execution_started_at=? "
                "WHERE owner_hash=? AND inbox_id=? AND recipient_device_id=? "
                "AND recipient_state='started' AND execution_state='not_started'",
                (token_hash, claimant_id.strip(), lease_expiry, now, owner_hash, inbox_id, recipient_device_id.strip()),
            )
            if updated.rowcount != 1:
                return None
            return {"execution_token": token, "lease_expires_at": lease_expiry}

    def renew_handoff_execution_lease(
        self, *, owner_hash: str, inbox_id: int, recipient_device_id: str,
        claimant_id: str, execution_token: str, lease_seconds: int = 60,
    ) -> str | None:
        """Renew a live execution lease without changing its one-time token.

        Expired leases are never revived. The lease is always capped at the
        original handoff deadline and the source task must remain non-terminal.
        """
        if not isinstance(owner_hash, str) or len(owner_hash) != 64 or any(c not in "0123456789abcdef" for c in owner_hash):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(inbox_id) is not int or inbox_id < 1:
            raise ValueError("inbox_id must be a positive integer.")
        for value, name in ((recipient_device_id, "recipient_device_id"), (claimant_id, "claimant_id")):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{name} must be bounded non-empty text.")
        if not isinstance(execution_token, str) or not 32 <= len(execution_token) <= 128:
            raise ValueError("execution_token is invalid.")
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be an integer from 5 to 300.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        supplied_hash = hashlib.sha256(execution_token.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT task_id, handoff_payload_json, execution_token_hash, execution_claimant, "
                "execution_lease_expires_at, execution_state, started_by FROM task_handoff_inbox "
                "WHERE owner_hash=? AND inbox_id=? AND recipient_device_id=? AND recipient_state='started'",
                (owner_hash, inbox_id, recipient_device_id.strip()),
            ).fetchone()
            if row is None or row["execution_state"] != "active":
                return None
            if (row["execution_claimant"] != claimant_id.strip() or row["started_by"] != claimant_id.strip()
                    or not isinstance(row["execution_token_hash"], str)):
                return None
            if not secrets.compare_digest(row["execution_token_hash"], supplied_hash):
                return None
            try:
                payload = json.loads(row["handoff_payload_json"])
                expiry = datetime.fromisoformat(payload.get("expires_at"))
                valid_expiry = expiry.tzinfo is not None and expiry.utcoffset() is not None
                current_lease = datetime.fromisoformat(row["execution_lease_expires_at"])
                valid_lease = current_lease.tzinfo is not None and current_lease.utcoffset() is not None
            except (TypeError, ValueError, AttributeError):
                valid_expiry = valid_lease = False
                expiry = current_lease = now_dt
            task = db.execute(
                "SELECT state FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                (row["task_id"], owner_hash),
            ).fetchone()
            if (not valid_expiry or not valid_lease or expiry.astimezone(timezone.utc) <= now_dt
                    or current_lease.astimezone(timezone.utc) <= now_dt or task is None or task["state"] in _TERMINAL):
                db.execute(
                    "UPDATE task_handoff_inbox SET execution_state='uncertain', execution_token_hash=NULL "
                    "WHERE owner_hash=? AND inbox_id=? AND execution_state='active'",
                    (owner_hash, inbox_id),
                )
                return None
            new_expiry = min(
                max(current_lease.astimezone(timezone.utc), now_dt + timedelta(seconds=lease_seconds)),
                expiry.astimezone(timezone.utc),
            ).isoformat()
            updated = db.execute(
                "UPDATE task_handoff_inbox SET execution_lease_expires_at=? "
                "WHERE owner_hash=? AND inbox_id=? AND recipient_device_id=? AND recipient_state='started' "
                "AND execution_state='active' AND execution_token_hash=? AND execution_claimant=? "
                "AND started_by=? AND execution_lease_expires_at>?",
                (new_expiry, owner_hash, inbox_id, recipient_device_id.strip(), supplied_hash,
                 claimant_id.strip(), claimant_id.strip(), now),
            )
            return new_expiry if updated.rowcount == 1 else None

    def record_handoff_execution_receipt(
        self, *, owner_hash: str, inbox_id: int, recipient_device_id: str,
        claimant_id: str, execution_token: str, outcome: str,
        result_sha256: str,
    ) -> bool:
        """Persist one terminal receipt for an active recipient execution lease.

        Only a digest is retained; task output and exception text are not copied
        into the control-plane inbox. Expired or ambiguous executions fail closed.
        """
        if not isinstance(owner_hash, str) or len(owner_hash) != 64 or any(c not in "0123456789abcdef" for c in owner_hash):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(inbox_id) is not int or inbox_id < 1:
            raise ValueError("inbox_id must be a positive integer.")
        for value, name in ((recipient_device_id, "recipient_device_id"), (claimant_id, "claimant_id")):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{name} must be bounded non-empty text.")
        if not isinstance(execution_token, str) or not 32 <= len(execution_token) <= 128:
            raise ValueError("execution_token is invalid.")
        if outcome not in {"succeeded", "failed"}:
            raise ValueError("outcome must be succeeded or failed.")
        if not isinstance(result_sha256, str) or len(result_sha256) != 64 or any(c not in "0123456789abcdef" for c in result_sha256):
            raise ValueError("result_sha256 must be a lowercase SHA-256 digest.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        supplied_hash = hashlib.sha256(execution_token.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT task_id, handoff_payload_json, execution_token_hash, execution_claimant, "
                "execution_lease_expires_at, execution_state, started_by FROM task_handoff_inbox "
                "WHERE owner_hash=? AND inbox_id=? AND recipient_device_id=? AND recipient_state='started'",
                (owner_hash, inbox_id, recipient_device_id.strip()),
            ).fetchone()
            if row is None or row["execution_state"] != "active":
                return False
            if (row["execution_claimant"] != claimant_id.strip() or row["started_by"] != claimant_id.strip()
                    or not isinstance(row["execution_token_hash"], str)):
                return False
            if not secrets.compare_digest(row["execution_token_hash"], supplied_hash):
                return False
            try:
                payload = json.loads(row["handoff_payload_json"])
                expiry = datetime.fromisoformat(payload.get("expires_at"))
                valid_expiry = expiry.tzinfo is not None and expiry.utcoffset() is not None
                lease_expiry = datetime.fromisoformat(row["execution_lease_expires_at"])
                valid_lease = lease_expiry.tzinfo is not None and lease_expiry.utcoffset() is not None
            except (TypeError, ValueError, AttributeError):
                valid_expiry = valid_lease = False
                expiry = lease_expiry = now_dt
            task = db.execute(
                "SELECT state FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                (row["task_id"], owner_hash),
            ).fetchone()
            if (not valid_expiry or not valid_lease or expiry.astimezone(timezone.utc) <= now_dt
                    or lease_expiry.astimezone(timezone.utc) <= now_dt or task is None or task["state"] in _TERMINAL):
                db.execute(
                    "UPDATE task_handoff_inbox SET execution_state='uncertain', execution_token_hash=NULL "
                    "WHERE owner_hash=? AND inbox_id=? AND execution_state='active'",
                    (owner_hash, inbox_id),
                )
                return False
            updated = db.execute(
                "UPDATE task_handoff_inbox SET execution_state=?, execution_outcome=?, "
                "execution_result_sha256=?, execution_completed_at=?, execution_token_hash=NULL "
                "WHERE owner_hash=? AND inbox_id=? AND recipient_device_id=? AND recipient_state='started' "
                "AND execution_state='active' AND execution_token_hash=? AND execution_claimant=? AND started_by=? "
                "AND execution_lease_expires_at>?",
                (outcome, outcome, result_sha256, now, owner_hash, inbox_id, recipient_device_id.strip(),
                 supplied_hash, claimant_id.strip(), claimant_id.strip(), now),
            )
            return updated.rowcount == 1

    def deliver_handoff_dispatch(
        self, *, owner_hash: str, dispatch_id: int, claimant_id: str,
        claim_token: str, recipient_device_id: str,
    ) -> dict[str, Any]:
        """Atomically write a durable recipient inbox record and mark outbox delivered.

        This is a delivery acknowledgement, not recipient execution. Replays for
        the same dispatch/device return the existing inbox receipt.
        """
        if (
            not isinstance(owner_hash, str) or len(owner_hash) != 64
            or any(char not in "0123456789abcdef" for char in owner_hash)
        ):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(dispatch_id) is not int or dispatch_id < 1:
            raise ValueError("dispatch_id must be a positive integer.")
        if (
            not isinstance(claimant_id, str) or not claimant_id.strip()
            or len(claimant_id) > 200 or "\x00" in claimant_id
        ):
            raise ValueError("claimant_id must be bounded non-empty text.")
        if not isinstance(claim_token, str) or not 32 <= len(claim_token) <= 128:
            raise ValueError("claim_token is invalid.")
        if (
            not isinstance(recipient_device_id, str) or not recipient_device_id.strip()
            or len(recipient_device_id) > 200 or "\x00" in recipient_device_id
        ):
            raise ValueError("recipient_device_id must be bounded non-empty text.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            outbox = db.execute(
                "SELECT * FROM task_handoff_outbox WHERE dispatch_id=? AND owner_hash=?",
                (dispatch_id, owner_hash),
            ).fetchone()
            if outbox is None:
                raise KeyError("handoff dispatch not found.")
            if outbox["state"] == "delivered":
                inbox = db.execute(
                    "SELECT * FROM task_handoff_inbox WHERE dispatch_key=?",
                    (outbox["dispatch_key"],),
                ).fetchone()
                if inbox is None or inbox["recipient_device_id"] != recipient_device_id:
                    raise WorkflowConflict("handoff delivery receipt does not match the recipient.")
                return {
                    "inbox_id": inbox["inbox_id"], "dispatch_key": inbox["dispatch_key"],
                    "target_worker": inbox["target_worker"],
                    "recipient_device_id": inbox["recipient_device_id"],
                    "delivered_at": inbox["delivered_at"], "state": "delivered",
                }
            if (
                outbox["state"] != "reserved"
                or outbox["claimed_by"] != claimant_id.strip()
                or outbox["claim_token"] != claim_token
                or not outbox["claim_expires_at"]
                or outbox["claim_expires_at"] <= now
            ):
                raise WorkflowConflict("handoff dispatch claim is stale or unavailable.")
            try:
                expiry = datetime.fromisoformat(outbox["expires_at"])
                valid_expiry = expiry.tzinfo is not None and expiry.utcoffset() is not None
            except (TypeError, ValueError):
                valid_expiry = False
                expiry = now_dt
            if not valid_expiry or expiry.astimezone(timezone.utc) <= now_dt:
                db.execute(
                    "UPDATE task_handoff_outbox SET state='cancelled', claim_token=NULL, "
                    "claimed_by=NULL, claim_expires_at=NULL, updated_at=? "
                    "WHERE dispatch_id=? AND owner_hash=? AND state='reserved'",
                    (now, dispatch_id, owner_hash),
                )
                # Commit the cancellation before surfacing the expiry error;
                # otherwise the surrounding transaction would roll it back.
                db.commit()
                raise WorkflowTransitionError("handoff has expired.")
            task = db.execute(
                "SELECT state FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                (outbox["task_id"], owner_hash),
            ).fetchone()
            if task is None or task["state"] in _TERMINAL:
                db.execute(
                    "UPDATE task_handoff_outbox SET state='cancelled', claim_token=NULL, "
                    "claimed_by=NULL, claim_expires_at=NULL, updated_at=? "
                    "WHERE dispatch_id=? AND owner_hash=? AND state='reserved' "
                    "AND claimed_by=? AND claim_token=?",
                    (now, dispatch_id, owner_hash, claimant_id.strip(), claim_token),
                )
                # Persist the cancellation before reporting that delivery is no
                # longer eligible; otherwise transaction rollback would restore
                # a stale reservation claim.
                db.commit()
                raise WorkflowTransitionError("source task is no longer eligible for delivery.")
            db.execute(
                "INSERT INTO task_handoff_inbox (dispatch_key, owner_hash, task_id, "
                "handoff_sequence, target_worker, recipient_device_id, data_scope, "
                "handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, delivered_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    outbox["dispatch_key"], owner_hash, outbox["task_id"],
                    outbox["handoff_sequence"], outbox["target_worker"],
                    recipient_device_id.strip(), outbox["data_scope"],
                    outbox["handoff_payload_json"], outbox["activation_version"],
                    outbox["activation_digest"], outbox["activation_activated_at"],
                    outbox["activation_id"], now,
                ),
            )
            updated = db.execute(
                "UPDATE task_handoff_outbox SET state='delivered', claim_token=NULL, "
                "claimed_by=NULL, claim_expires_at=NULL, updated_at=? "
                "WHERE dispatch_id=? AND owner_hash=? AND state='reserved' "
                "AND claim_token=? AND claimed_by=? AND claim_expires_at>?",
                (now, dispatch_id, owner_hash, claim_token, claimant_id.strip(), now),
            )
            if updated.rowcount != 1:
                raise WorkflowConflict("handoff dispatch claim changed during delivery.")
            inbox = db.execute(
                "SELECT inbox_id, dispatch_key, target_worker, recipient_device_id, delivered_at "
                "FROM task_handoff_inbox WHERE dispatch_key=?",
                (outbox["dispatch_key"],),
            ).fetchone()
            return {
                "inbox_id": inbox["inbox_id"], "dispatch_key": inbox["dispatch_key"],
                "target_worker": inbox["target_worker"],
                "recipient_device_id": inbox["recipient_device_id"],
                "delivered_at": inbox["delivered_at"], "state": "delivered",
            }

    def list_reserved_handoff_dispatches(self, *, owner_hash: str, limit: int = 50):
        """Return owner-scoped outbox reservations awaiting a trusted consumer."""
        if (
            not isinstance(owner_hash, str) or len(owner_hash) != 64
            or any(char not in "0123456789abcdef" for char in owner_hash)
        ):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT dispatch_id, task_id, handoff_sequence, dispatch_key, target_worker, "
                "data_scope, handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, state, created_at, updated_at, expires_at "
                "FROM task_handoff_outbox WHERE owner_hash=? AND state='reserved' "
                "ORDER BY dispatch_id LIMIT ?",
                (owner_hash, limit),
            ).fetchall()
            return [{
                "dispatch_id": row["dispatch_id"],
                "task_id": row["task_id"],
                "handoff_sequence": row["handoff_sequence"],
                "dispatch_key": row["dispatch_key"],
                "target_worker": row["target_worker"],
                "data_scope": row["data_scope"],
                "handoff_payload": json.loads(row["handoff_payload_json"]),
                "activation_version": row["activation_version"],
                "activation_digest": row["activation_digest"],
                "activation_activated_at": row["activation_activated_at"],
                "activation_id": row["activation_id"],
                "state": row["state"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "expires_at": row["expires_at"],
            } for row in rows]

    def claim_reserved_handoff_dispatches(
        self, *, owner_hash: str, claimant_id: str, limit: int = 10,
        lease_seconds: int = 60,
    ):
        """Atomically lease pending handoff reservations to one dispatcher.

        Expired claims are reclaimable. The opaque claim token fences stale
        dispatchers; this method does not authorize delivery or execution.
        """
        if (
            not isinstance(owner_hash, str) or len(owner_hash) != 64
            or any(char not in "0123456789abcdef" for char in owner_hash)
        ):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if (
            not isinstance(claimant_id, str) or not claimant_id.strip()
            or len(claimant_id) > 200 or "\x00" in claimant_id
        ):
            raise ValueError("claimant_id must be bounded non-empty text.")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer from 1 to 50.")
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be an integer from 5 to 300.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        claimed = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT dispatch_id, task_id, expires_at FROM task_handoff_outbox "
                "WHERE owner_hash=? AND state='reserved' "
                "AND (claim_token IS NULL OR claim_expires_at IS NULL OR claim_expires_at<=?) "
                "ORDER BY dispatch_id LIMIT ?",
                (owner_hash, now, limit),
            ).fetchall()
            for row in rows:
                source_task = db.execute(
                    "SELECT state FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                    (row["task_id"], owner_hash),
                ).fetchone()
                if source_task is None or source_task["state"] in _TERMINAL:
                    db.execute(
                        "UPDATE task_handoff_outbox SET state='cancelled', claim_token=NULL, "
                        "claimed_by=NULL, claim_expires_at=NULL, updated_at=? "
                        "WHERE dispatch_id=? AND owner_hash=? AND state='reserved'",
                        (now, row["dispatch_id"], owner_hash),
                    )
                    continue
                try:
                    handoff_expiry = datetime.fromisoformat(row["expires_at"])
                    valid_expiry = (
                        handoff_expiry.tzinfo is not None
                        and handoff_expiry.utcoffset() is not None
                    )
                except (TypeError, ValueError):
                    valid_expiry = False
                    handoff_expiry = now_dt
                if not valid_expiry or handoff_expiry.astimezone(timezone.utc) <= now_dt:
                    db.execute(
                        "UPDATE task_handoff_outbox SET state='cancelled', claim_token=NULL, "
                        "claimed_by=NULL, claim_expires_at=NULL, updated_at=? "
                        "WHERE dispatch_id=? AND owner_hash=? AND state='reserved'",
                        (now, row["dispatch_id"], owner_hash),
                    )
                    continue
                token = secrets.token_urlsafe(32)
                updated = db.execute(
                    "UPDATE task_handoff_outbox SET claim_token=?, claimed_by=?, "
                    "claim_expires_at=?, claim_attempts=claim_attempts+1, updated_at=? "
                    "WHERE dispatch_id=? AND owner_hash=? AND state='reserved' "
                    "AND (claim_token IS NULL OR claim_expires_at IS NULL OR claim_expires_at<=?)",
                    (token, claimant_id.strip(), expires, now, row["dispatch_id"], owner_hash, now),
                )
                if updated.rowcount != 1:
                    continue
                record = db.execute(
                    "SELECT dispatch_id, task_id, handoff_sequence, dispatch_key, target_worker, "
                    "data_scope, handoff_payload_json, activation_version, activation_digest, "
                    "activation_activated_at, activation_id, state, created_at, updated_at, expires_at, "
                    "claim_token, claimed_by, claim_expires_at, claim_attempts "
                    "FROM task_handoff_outbox WHERE dispatch_id=?",
                    (row["dispatch_id"],),
                ).fetchone()
                claimed.append({
                    "dispatch_id": record["dispatch_id"],
                    "task_id": record["task_id"],
                    "handoff_sequence": record["handoff_sequence"],
                    "dispatch_key": record["dispatch_key"],
                    "target_worker": record["target_worker"],
                    "data_scope": record["data_scope"],
                    "handoff_payload": json.loads(record["handoff_payload_json"]),
                    "activation_version": record["activation_version"],
                    "activation_digest": record["activation_digest"],
                    "activation_activated_at": record["activation_activated_at"],
                    "activation_id": record["activation_id"],
                    "state": record["state"],
                    "claim_token": record["claim_token"],
                    "claimed_by": record["claimed_by"],
                    "claim_expires_at": record["claim_expires_at"],
                    "claim_attempts": record["claim_attempts"],
                    "expires_at": record["expires_at"],
                })
        return claimed

    def renew_handoff_dispatch_claim(
        self, *, dispatch_id: int, claimant_id: str, claim_token: str,
        lease_seconds: int = 60, owner_hash: str | None = None,
    ) -> str | None:
        """Extend a live reservation claim; stale or expired tokens cannot revive it."""
        if owner_hash is not None and (
            not isinstance(owner_hash, str) or len(owner_hash) != 64
            or any(ch not in "0123456789abcdef" for ch in owner_hash)
        ):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(dispatch_id) is not int or dispatch_id < 1:
            raise ValueError("dispatch_id must be a positive integer.")
        if (
            not isinstance(claimant_id, str) or not claimant_id.strip()
            or len(claimant_id) > 200 or "\x00" in claimant_id
        ):
            raise ValueError("claimant_id must be bounded non-empty text.")
        if not isinstance(claim_token, str) or not 32 <= len(claim_token) <= 128:
            raise ValueError("claim_token is invalid.")
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be an integer from 5 to 300.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                "UPDATE task_handoff_outbox SET claim_expires_at=?, updated_at=? "
                "WHERE dispatch_id=? AND state='reserved' AND claimed_by=? "
                "AND claim_token=? AND claim_expires_at>? AND (? IS NULL OR owner_hash=?)",
                (expires, now, dispatch_id, claimant_id.strip(), claim_token, now, owner_hash, owner_hash),
            )
            return expires if updated.rowcount == 1 else None

    def release_handoff_dispatch_claim(
        self, *, dispatch_id: int, claimant_id: str, claim_token: str,
        owner_hash: str | None = None,
    ) -> bool:
        """Release a still-current reservation claim without changing its state."""
        if owner_hash is not None and (
            not isinstance(owner_hash, str) or len(owner_hash) != 64
            or any(ch not in "0123456789abcdef" for ch in owner_hash)
        ):
            raise ValueError("owner_hash must be a lowercase SHA-256 digest.")
        if type(dispatch_id) is not int or dispatch_id < 1:
            raise ValueError("dispatch_id must be a positive integer.")
        if (
            not isinstance(claimant_id, str) or not claimant_id.strip()
            or len(claimant_id) > 200 or "\x00" in claimant_id
        ):
            raise ValueError("claimant_id must be bounded non-empty text.")
        if not isinstance(claim_token, str) or not 32 <= len(claim_token) <= 128:
            raise ValueError("claim_token is invalid.")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                "UPDATE task_handoff_outbox SET claim_token=NULL, claimed_by=NULL, "
                "claim_expires_at=NULL, updated_at=? WHERE dispatch_id=? AND state='reserved' "
                "AND claimed_by=? AND claim_token=? AND claim_expires_at>? "
                "AND (? IS NULL OR owner_hash=?)",
                (now, dispatch_id, claimant_id.strip(), claim_token, now, owner_hash, owner_hash),
            )
            return updated.rowcount == 1

    def append_task_feedback(
        self, task_id: str, *, owner_id: str, actor_id: str,
        rating: int, corrected: bool, expected_version: int,
    ):
        """Atomically append one owner-authenticated rating to a terminal task."""
        from automation.task_runtime import TaskEvent
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200:
            raise ValueError("task_id must be non-empty bounded text.")
        if (not isinstance(actor_id, str) or not actor_id.strip()
                or len(actor_id) > 200 or "\x00" in actor_id):
            raise ValueError("actor_id must be non-empty bounded text.")
        if type(rating) is not int or not 1 <= rating <= 5:
            raise ValueError("rating must be an integer from 1 to 5.")
        if type(corrected) is not bool:
            raise ValueError("corrected must be a boolean.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 200 or "\x00" in owner_id
                or owner_id.strip() != actor_id.strip()):
            raise PermissionError("task feedback actor must match the authenticated owner.")
        payload_json = _bounded_json(
            {"rating": rating, "corrected": corrected}, 1024, "task feedback",
        )
        now = _now()
        owner_hash = self.owner_digest(owner_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=? AND owner_hash=?",
                (task_id, owner_hash),
            ).fetchone()
            if row is None:
                raise KeyError("task not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("task version changed; reload before submitting feedback.")
            if row["state"] not in {"succeeded", "failed"}:
                raise WorkflowTransitionError(
                    "feedback is accepted only for completed or failed tasks."
                )
            prior = db.execute(
                "SELECT 1 FROM task_events WHERE task_id=? AND kind='task.feedback' LIMIT 1",
                (task_id,),
            ).fetchone()
            if prior:
                raise WorkflowConflict("task feedback has already been submitted.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
                (task_id,),
            ).fetchone()[0]
            updated = db.execute(
                "UPDATE workflow_runs SET updated_at=?, version=version+1 "
                "WHERE run_id=? AND version=? AND owner_hash=?",
                (now, task_id, expected_version, owner_hash),
            )
            if updated.rowcount != 1:
                raise WorkflowConflict("task changed concurrently.")
            cursor = db.execute(
                "INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at) "
                "VALUES (?, ?, 'task.feedback', ?, ?, ?)",
                (task_id, sequence, actor_id.strip(), payload_json, now),
            )
            return TaskEvent(
                cursor.lastrowid, task_id, sequence, "task.feedback",
                actor_id.strip(), json.loads(payload_json), now,
            )

    def get_learning_reconciliation_cursor(self, owner_id: str) -> int:
        """Return the durable replay cursor for one owner without exposing its identity."""
        owner_hash = self.owner_digest(owner_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT last_event_id FROM learning_reconciliation_cursors WHERE owner_hash=?",
                (owner_hash,),
            ).fetchone()
            return int(row["last_event_id"]) if row else 0

    def list_owner_task_events(
        self, owner_id: str, *, after_event_id: int = 0, limit: int = 100,
    ):
        """Return a bounded, globally ordered event page belonging only to one owner."""
        from automation.task_runtime import TaskEvent
        if type(after_event_id) is not int or after_event_id < 0:
            raise ValueError("after_event_id must be a non-negative integer.")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer from 1 to 500.")
        owner_hash = self.owner_digest(owner_id)
        with self._connect() as db:
            rows = db.execute(
                "SELECT e.* FROM task_events AS e "
                "JOIN workflow_runs AS r ON r.run_id=e.task_id "
                "WHERE r.owner_hash=? AND e.event_id>? "
                "ORDER BY e.event_id LIMIT ?",
                (owner_hash, after_event_id, limit),
            ).fetchall()
            return [
                TaskEvent(
                    row["event_id"], row["task_id"], row["sequence"], row["kind"],
                    row["actor_id"], json.loads(row["payload_json"]), row["created_at"],
                )
                for row in rows
            ]

    def advance_learning_reconciliation_cursor(
        self, owner_id: str, *, expected_event_id: int, next_event_id: int,
    ) -> int:
        """Compare-and-swap an owner cursor; only that owner's event IDs are accepted."""
        if (type(expected_event_id) is not int or expected_event_id < 0
                or type(next_event_id) is not int or next_event_id < expected_event_id):
            raise ValueError("reconciliation cursor values are invalid.")
        owner_hash = self.owner_digest(owner_id)
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT last_event_id FROM learning_reconciliation_cursors WHERE owner_hash=?",
                (owner_hash,),
            ).fetchone()
            current = int(row["last_event_id"]) if row else 0
            if current != expected_event_id:
                raise WorkflowConflict("learning reconciliation cursor changed concurrently.")
            if next_event_id > current:
                event = db.execute(
                    "SELECT 1 FROM task_events AS e "
                    "JOIN workflow_runs AS r ON r.run_id=e.task_id "
                    "WHERE r.owner_hash=? AND e.event_id=?",
                    (owner_hash, next_event_id),
                ).fetchone()
                if event is None:
                    raise ValueError("next_event_id must identify an event owned by this account.")
            if row is None:
                db.execute(
                    "INSERT INTO learning_reconciliation_cursors(owner_hash,last_event_id,updated_at) "
                    "VALUES (?,?,?)",
                    (owner_hash, next_event_id, now),
                )
            else:
                updated = db.execute(
                    "UPDATE learning_reconciliation_cursors SET last_event_id=?,updated_at=? "
                    "WHERE owner_hash=? AND last_event_id=?",
                    (next_event_id, now, owner_hash, expected_event_id),
                )
                if updated.rowcount != 1:
                    raise WorkflowConflict("learning reconciliation cursor changed concurrently.")
            return next_event_id

    def list_task_events(self, task_id: str, *, after_sequence: int = 0, limit: int = 100):
        from automation.task_runtime import TaskEvent
        if not isinstance(task_id, str) or not task_id:
            raise ValueError("task_id must be non-empty text.")
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence must be a non-negative integer.")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer from 1 to 500.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM task_events WHERE task_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                (task_id, after_sequence, limit),
            ).fetchall()
            return [TaskEvent(row["event_id"], row["task_id"], row["sequence"], row["kind"],
                              row["actor_id"], json.loads(row["payload_json"]), row["created_at"])
                    for row in rows]
