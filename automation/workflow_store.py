"""Durable state store for bounded workflow runs.

This module persists workflow definitions and lifecycle metadata only. It does
not schedule work, execute handlers, or automatically replay interrupted runs.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from core.owner_erasure_fence import OwnerErasureFence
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
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        encoded_size = len(encoded.encode("utf-8"))
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError(f"{field} must be JSON-serializable.") from exc
    if encoded_size > limit:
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
    approved_by: str | None
    approved_at: str | None
    approved_session_hash: str | None
    approval_digest: str | None
    owner_id: str | None = None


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
                    owner_id TEXT,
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
                    approved_by TEXT,
                    approved_at TEXT,
                    approval_digest TEXT,
                    approved_session_hash TEXT
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(workflow_runs)")}
            for column in ("approved_by", "approved_at", "approval_digest", "approved_session_hash", "owner_id"):
                if column not in columns:
                    db.execute("ALTER TABLE workflow_runs ADD COLUMN " + column + " TEXT")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_runs_state_updated "
                "ON workflow_runs(state, updated_at)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_runs_lease "
                "ON workflow_runs(state, lease_expires_at)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_runs_owner_state_created "
                "ON workflow_runs(owner_id, state, created_at DESC)"
            )
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS workflow_runs_owner_immutable
                BEFORE UPDATE OF owner_id ON workflow_runs
                WHEN OLD.owner_id IS NOT NEW.owner_id
                BEGIN
                    SELECT RAISE(ABORT, 'workflow owner is immutable');
                END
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
                CREATE TABLE IF NOT EXISTS learning_reconciliation_cursors (
                    owner_digest TEXT PRIMARY KEY,
                    last_event_id INTEGER NOT NULL CHECK(last_event_id >= 0),
                    updated_at TEXT NOT NULL
                )
            """)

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
            approved_by=row["approved_by"],
            approved_at=row["approved_at"],
            approved_session_hash=row["approved_session_hash"],
            approval_digest=row["approval_digest"],
            owner_id=row["owner_id"] if "owner_id" in row.keys() else None,
        )

    def create(
        self, *, idempotency_key: str, workflow_name: str,
        definition: list[dict[str, Any]], owner_id: str | None = None,
        erasure_fence: OwnerErasureFence | None = None,
        initial_event: dict[str, Any] | None = None,
    ) -> WorkflowRun:
        if owner_id is not None and (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("owner_id must be non-empty bounded text.")
        owner = owner_id.strip() if owner_id is not None else None
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key.strip()
            or len(idempotency_key) > _MAX_KEY_CHARS
            or "\x00" in idempotency_key
        ):
            raise ValueError("idempotency_key must be non-empty text of at most 200 characters.")
        key = idempotency_key.strip()
        name = self._validate_name(workflow_name)
        canonical = self._validate_definition(definition)
        definition_json = _bounded_json(canonical, _MAX_DEFINITION_BYTES, "definition")
        digest = hashlib.sha256(
            (name + "\n" + definition_json).encode("utf-8")
        ).hexdigest()
        if initial_event is not None and (
            not isinstance(initial_event, dict)
            or set(initial_event) != {"kind", "actor_id", "payload"}
            or initial_event.get("kind") != "task.created"
            or not isinstance(initial_event.get("actor_id"), str)
            or not isinstance(initial_event.get("payload"), dict)
        ):
            raise ValueError("initial_event must be a task.created event with actor_id and payload.")
        if erasure_fence is not None:
            if not isinstance(erasure_fence, OwnerErasureFence):
                raise TypeError("erasure_fence_must_be_OwnerErasureFence")
            if owner is None:
                raise ValueError("owner_id_required_with_erasure_fence")
        now = _now()
        # The owner fence lock spans the complete durable create transaction.
        # A tombstone therefore either commits first and blocks this write, or
        # waits until this bounded write has committed.
        guard = erasure_fence.owner_write_guard(owner_id=owner) if erasure_fence is not None else nullcontext()
        with guard:
            with self._connect() as db:
                # Serialize the read-before-insert path so concurrent retries with
                # the same key return the same run instead of leaking IntegrityError.
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT * FROM workflow_runs WHERE idempotency_key=?", (key,)
                ).fetchone()
                if existing:
                    if existing["request_digest"] != digest:
                        raise WorkflowConflict("idempotency key was already used for a different workflow.")
                    if existing["owner_id"] != owner:
                        raise WorkflowConflict("idempotency key belongs to a different task owner.")
                    if initial_event is not None:
                        prior = db.execute(
                            "SELECT 1 FROM task_events WHERE task_id=? AND kind='task.created' LIMIT 1",
                            (existing["run_id"],),
                        ).fetchone()
                        if prior is None:
                            self._append_task_event_in_transaction(
                                db, existing["run_id"], kind=initial_event["kind"],
                                actor_id=initial_event["actor_id"], payload=initial_event["payload"],
                                expected_version=existing["version"], now=now,
                            )
                            existing = db.execute(
                                "SELECT * FROM workflow_runs WHERE run_id=?",
                                (existing["run_id"],),
                            ).fetchone()
                    return self._row(existing)
                run_id = secrets.token_urlsafe(18)
                db.execute("""
                    INSERT INTO workflow_runs (
                        run_id, owner_id, idempotency_key, request_digest, workflow_name,
                        definition_json, state, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """, (run_id, owner, key, digest, name, definition_json, now, now))
                if initial_event is not None:
                    self._append_task_event_in_transaction(
                        db, run_id, kind=initial_event["kind"],
                        actor_id=initial_event["actor_id"], payload=initial_event["payload"],
                        expected_version=0, now=now,
                    )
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
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # The lease may expire while BEGIN IMMEDIATE waits for a writer.
            # Sample the authoritative time after lock acquisition.
            now = _now()
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before approving.")
            if row["state"] != "queued":
                raise WorkflowTransitionError("only queued workflows can be approved.")
            updated = db.execute("""
                UPDATE workflow_runs SET approved_by=?, approved_at=?,
                    approval_digest=request_digest, approved_session_hash=?,
                    updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='queued'
            """, (actor_id.strip(), now, session_hash, now, run_id, expected_version))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def claim_next(
        self, *, worker_id: str, lease_seconds: int = 60,
        require_owner: bool = False, owner_id: str | None = None,
        approval_session_is_live: Callable[[str], bool] | None = None,
    ) -> WorkflowRun | None:
        """Atomically claim queued work and optionally revalidate approval sessions."""
        if type(require_owner) is not bool:
            raise ValueError("require_owner must be a boolean.")
        if approval_session_is_live is not None and not callable(approval_session_is_live):
            raise TypeError("approval_session_is_live must be callable or None.")
        if owner_id is not None and (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("owner_id must be non-empty bounded text.")
        if owner_id is not None and not require_owner:
            raise ValueError("owner-scoped claims must require owned tasks.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        with self._connect() as db:
            # Serialize selection and claim so concurrent workers cannot claim
            # the same queued run. Sample time only after the write lock is
            # acquired; otherwise lock contention can consume the new lease
            # before the worker has even received it.
            db.execute("BEGIN IMMEDIATE")
            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat()
            lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
            clauses = ["state='queued'"]
            params: list[object] = []
            if require_owner:
                clauses.append("owner_id IS NOT NULL")
            if owner_id is not None:
                clauses.append("owner_id=?")
                params.append(owner_id.strip())
            rows = db.execute(
                "SELECT * FROM workflow_runs WHERE " + " AND ".join(clauses)
                + " ORDER BY created_at, run_id LIMIT 100", params,
            ).fetchall()
            def approval_is_valid(candidate):
                if not self._requires_approval(json.loads(candidate["definition_json"])):
                    return True
                if not (
                    candidate["approved_by"] and candidate["approved_at"]
                    and candidate["approved_session_hash"]
                    and candidate["approval_digest"] == candidate["request_digest"]
                ):
                    return False
                if approval_session_is_live is None:
                    return True
                try:
                    return approval_session_is_live(candidate["approved_session_hash"]) is True
                except Exception:
                    return False

            row = next((candidate for candidate in rows if approval_is_valid(candidate)), None)
            if row is None:
                return None
            updated = db.execute("""
                UPDATE workflow_runs SET state='running', updated_at=?,
                    version=version+1, attempts=attempts+1, lease_owner=?,
                    lease_expires_at=?
                WHERE run_id=? AND version=? AND state='queued'
            """, (now, worker_id.strip(), lease_expires, row["run_id"], row["version"]))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run was claimed concurrently.")
            claimed = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (row["run_id"],)
            ).fetchone()
            return self._row(claimed)

    def renew_lease(
        self, run_id: str, *, worker_id: str, expected_version: int,
        lease_seconds: int = 60,
    ) -> WorkflowRun:
        """Renew only the active worker's unexpired lease using compare-and-swap."""
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Lease validity is evaluated only after obtaining the write lock.
            # Computing this before BEGIN IMMEDIATE lets a lease expire while
            # waiting for another writer yet still pass against a stale clock.
            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat()
            lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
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
                UPDATE workflow_runs SET lease_expires_at=?, updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='running'
                    AND lease_owner=? AND lease_expires_at>=?
            """, (lease_expires, now, run_id, expected_version, worker_id, now))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow lease changed concurrently or expired.")
            renewed = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            return self._row(renewed)

    def get(self, run_id: str, *, owner_id: str | None = None) -> WorkflowRun | None:
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be non-empty text.")
        if owner_id is not None and (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("owner_id must be non-empty bounded text.")
        with self._connect() as db:
            if owner_id is None:
                row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            else:
                row = db.execute(
                    "SELECT * FROM workflow_runs WHERE run_id=? AND owner_id=?",
                    (run_id, owner_id.strip()),
                ).fetchone()
            return self._row(row) if row else None

    def list_runs(
        self, *, state: str | None = None, limit: int = 50,
        owner_id: str | None = None,
    ) -> list[WorkflowRun]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if state is not None and state not in _STATES:
            raise ValueError("Unknown workflow state.")
        if owner_id is not None and (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("owner_id must be non-empty bounded text.")
        with self._connect() as db:
            clauses = []
            params: list[Any] = []
            if state is not None:
                clauses.append("state=?")
                params.append(state)
            if owner_id is not None:
                clauses.append("owner_id=?")
                params.append(owner_id.strip())
            where = " WHERE " + " AND ".join(clauses) if clauses else ""
            params.append(limit)
            rows = db.execute(
                "SELECT * FROM workflow_runs" + where + " ORDER BY created_at DESC LIMIT ?",
                tuple(params),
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
        expected_lease_owner: str | None = None,
    ) -> WorkflowRun:
        if to_state not in _STATES:
            raise ValueError("Unknown workflow state.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        if to_state in {"succeeded", "failed"} and expected_lease_owner is None:
            raise WorkflowTransitionError("terminal worker outcomes require the current lease owner.")
        if expected_lease_owner is not None and (
            not isinstance(expected_lease_owner, str)
            or not expected_lease_owner.strip()
            or len(expected_lease_owner) > 200
            or "\x00" in expected_lease_owner
        ):
            raise ValueError("expected_lease_owner must be non-empty bounded text.")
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

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Lease validity and new lease expiry must use time sampled only
            # after acquiring the SQLite write lock.
            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat()
            lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat() if to_state == "running" else None
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            current = self._row(row)
            if current.version != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before updating.")
            if to_state in {"succeeded", "failed"}:
                if row["state"] != "running" or row["lease_owner"] != expected_lease_owner.strip():
                    raise WorkflowTransitionError("only the current worker may commit a terminal outcome.")
                if not row["lease_expires_at"] or row["lease_expires_at"] < now:
                    raise WorkflowConflict("expired workflow lease cannot commit a terminal outcome.")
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
                    lease_expires_at=?
                WHERE run_id=? AND version=?
            """, (
                to_state, result_json, error_code, now, attempts, lease_owner,
                lease_expires, run_id, expected_version
            ))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            db.commit()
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
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _now()
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before approving.")
            if row["state"] != "queued":
                raise WorkflowTransitionError("only queued workflows can be approved.")
            updated = db.execute("""
                UPDATE workflow_runs SET approved_by=?, approved_at=?,
                    approval_digest=request_digest, approved_session_hash=?,
                    updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='queued'
            """, (actor_id.strip(), now, session_hash, now, run_id, expected_version))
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
        if owner_id is not None and (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("owner_id must be non-empty bounded text.")
        changed: list[WorkflowRun] = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat()
            if owner_id is None:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state='running' "
                    "AND lease_expires_at IS NOT NULL AND lease_expires_at < ? "
                    "ORDER BY lease_expires_at LIMIT ?",
                    (now, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state='running' AND owner_id=? "
                    "AND lease_expires_at IS NOT NULL AND lease_expires_at < ? "
                    "ORDER BY lease_expires_at LIMIT ?",
                    (owner_id.strip(), now, limit),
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
    ) -> WorkflowRun:
        """Commit a state transition and its audit event atomically.

        When expected_lease_owner is supplied, validate the active, unexpired
        worker lease inside the same write transaction as the terminal commit.
        """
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
        if to_state in {"succeeded", "failed"} and expected_lease_owner is None:
            raise WorkflowTransitionError("terminal worker outcomes require the current lease owner.")
        if expected_lease_owner is not None and (
            not isinstance(expected_lease_owner, str)
            or not expected_lease_owner.strip()
            or len(expected_lease_owner) > 200
            or "\x00" in expected_lease_owner
        ):
            raise ValueError("expected_lease_owner must be non-empty bounded text.")
        if error_code is not None and (
            not isinstance(error_code, str) or not error_code or len(error_code) > 100
            or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for ch in error_code)
        ):
            raise ValueError("error_code must be a bounded machine-readable code.")
        result_json = None if result is None else _bounded_json(result, _MAX_RESULT_BYTES, "result")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Re-evaluate lease expiry after the write lock is acquired; a
            # caller may have waited long enough for the worker lease to expire.
            now = _now()
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            current = self._row(row)
            if current.version != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before updating.")
            if expected_lease_owner is not None:
                if row["state"] != "running" or row["lease_owner"] != expected_lease_owner.strip():
                    raise WorkflowTransitionError("only the current worker may commit a leased task.")
                if not row["lease_expires_at"] or row["lease_expires_at"] < now:
                    raise WorkflowConflict("expired workflow lease cannot commit a terminal state.")
            if to_state == "running" and self._requires_approval(current.definition):
                if not (row["approved_by"] and row["approved_at"] and row["approved_session_hash"]
                        and row["approval_digest"] == row["request_digest"]):
                    raise WorkflowTransitionError("workflow requires explicit approval before execution.")
            if to_state not in _TRANSITIONS[current.state]:
                raise WorkflowTransitionError(f"transition {current.state!r} -> {to_state!r} is not allowed.")
            updated = db.execute("""
                UPDATE workflow_runs SET state=?, result_json=?, error_code=?,
                    updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL
                WHERE run_id=? AND version=?
            """, (to_state, result_json, error_code, now, run_id, expected_version))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            self._append_task_event_in_transaction(
                db, run_id, kind=event_kind, actor_id=actor_id,
                payload=event_payload, expected_version=expected_version + 1, now=now,
            )
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def append_task_event(
        self, task_id: str, *, kind: str, actor_id: str,
        payload: dict[str, Any], expected_version: int,
    ):
        """Atomically append a bounded task event and increment the task version."""
        from automation.task_runtime import TaskEvent, _EVENT_KINDS
        if kind not in _EVENT_KINDS:
            raise ValueError("Unknown task event kind.")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if not isinstance(payload, dict):
            raise ValueError("task event payload must be an object.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        payload_json = _bounded_json(payload, 8 * 1024, "task event payload")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError("task not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("task version changed; reload before appending an event.")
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
            return TaskEvent(cursor.lastrowid, task_id, sequence, kind, actor_id.strip(),
                             json.loads(payload_json), now)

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


    def list_recent_task_events(self, task_id: str, *, limit: int = 100):
        """Read the newest bounded task-event page in chronological order."""
        from automation.task_runtime import TaskEvent
        if not isinstance(task_id, str) or not task_id:
            raise ValueError("task_id must be non-empty text.")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer from 1 to 500.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM task_events WHERE task_id=? "
                "ORDER BY sequence DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
            rows.reverse()
            return [
                TaskEvent(
                    row["event_id"], row["task_id"], row["sequence"], row["kind"],
                    row["actor_id"], json.loads(row["payload_json"]), row["created_at"],
                )
                for row in rows
            ]


    @staticmethod
    def _learning_owner_digest(owner_id: str) -> str:
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)):
            raise ValueError("learning_owner_invalid")
        return hashlib.sha256(b"yuki-learning-reconciliation-owner:v1:" + owner_id.strip().encode("utf-8")).hexdigest()

    def get_learning_reconciliation_cursor(self, owner_id: str) -> int:
        """Read an owner-keyed cursor without persisting the raw owner identifier."""
        digest = self._learning_owner_digest(owner_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT last_event_id FROM learning_reconciliation_cursors WHERE owner_digest=?",
                (digest,),
            ).fetchone()
            return int(row["last_event_id"]) if row else 0

    def advance_learning_reconciliation_cursor(
        self, owner_id: str, *, expected_event_id: int, next_event_id: int,
    ) -> int:
        """CAS an owner cursor only after the corresponding event page is handled."""
        digest = self._learning_owner_digest(owner_id)
        if (type(expected_event_id) is not int or expected_event_id < 0
                or type(next_event_id) is not int or next_event_id < expected_event_id):
            raise ValueError("learning_cursor_invalid")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT last_event_id FROM learning_reconciliation_cursors WHERE owner_digest=?",
                (digest,),
            ).fetchone()
            current = int(row["last_event_id"]) if row else 0
            if current != expected_event_id:
                raise WorkflowConflict("learning reconciliation cursor changed concurrently.")
            maximum = db.execute(
                "SELECT COALESCE(MAX(event_id), 0) FROM task_events"
            ).fetchone()[0]
            if next_event_id > maximum:
                raise ValueError("learning_cursor_cannot_skip_unobserved_events")
            if row is None:
                db.execute(
                    "INSERT INTO learning_reconciliation_cursors(owner_digest,last_event_id,updated_at) "
                    "VALUES(?,?,?)",
                    (digest, next_event_id, now),
                )
            else:
                updated = db.execute(
                    "UPDATE learning_reconciliation_cursors SET last_event_id=?,updated_at=? "
                    "WHERE owner_digest=? AND last_event_id=?",
                    (next_event_id, now, digest, expected_event_id),
                )
                if updated.rowcount != 1:
                    raise WorkflowConflict("learning reconciliation cursor changed concurrently.")
            return next_event_id

    def list_task_events_after_event_id(self, *, after_event_id: int, limit: int = 100):
        """Read a bounded, globally ordered event page for trusted maintenance only."""
        from automation.task_runtime import TaskEvent
        if type(after_event_id) is not int or after_event_id < 0:
            raise ValueError("after_event_id must be a non-negative integer.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM task_events WHERE event_id>? ORDER BY event_id LIMIT ?",
                (after_event_id, limit),
            ).fetchall()
            return [
                TaskEvent(
                    row["event_id"], row["task_id"], row["sequence"], row["kind"],
                    row["actor_id"], json.loads(row["payload_json"]), row["created_at"],
                )
                for row in rows
            ]
