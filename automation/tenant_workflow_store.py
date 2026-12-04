"""Tenant-scoped SQLite workflow persistence and lifecycle primitives.

This adapter is separate from the legacy global WorkflowRunStore API. It
migrates historical rows to an unassigned state and exposes tenant/principal
scoped create, read, list, approval, cancellation, worker claim, lease renewal,
completion/failure, progress/artifact receipts, and expired-lease recovery.
Retry creation and cross-principal worker pools remain intentionally absent.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import secrets
from typing import Any, Callable

from automation.task_ownership import TaskOwnerContext
from automation.workflow_store import (
    WorkflowConflict,
    WorkflowTransitionError,
    WorkflowRun,
    WorkflowRunStore,
    _MAX_DEFINITION_BYTES,
    _MAX_KEY_CHARS,
    _bounded_json,
    _now,
)


@dataclass(frozen=True, slots=True)
class OwnedWorkflowRun:
    """A workflow record returned only after matching persisted ownership."""

    tenant_id: str
    owner_principal_id: str
    run: WorkflowRun


class TenantWorkflowRunStore:
    """Fail-closed tenant-owned persistence adapter over the SQLite journal.

    Do not pass model-produced ownership. The caller must supply a context
    returned by the trusted host resolver. Every worker lifecycle method is
    scoped to that exact tenant/principal context. Cross-principal workload
    identities and retry creation require separate trusted policy.
    """

    def __init__(self, store: WorkflowRunStore):
        if not isinstance(store, WorkflowRunStore):
            raise TypeError("store must be a WorkflowRunStore.")
        self._store = store
        self._migrate()

    def _migrate(self) -> None:
        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            columns = {
                row["name"] for row in db.execute("PRAGMA table_info(workflow_runs)")
            }
            if "ownership_status" not in columns:
                db.execute(
                    "ALTER TABLE workflow_runs ADD COLUMN ownership_status "
                    "TEXT NOT NULL DEFAULT 'legacy_unassigned' "
                    "CHECK (ownership_status IN ('owned', 'legacy_unassigned'))"
                )
            if "tenant_id" not in columns:
                db.execute("ALTER TABLE workflow_runs ADD COLUMN tenant_id TEXT")
            if "owner_principal_id" not in columns:
                db.execute("ALTER TABLE workflow_runs ADD COLUMN owner_principal_id TEXT")
            db.execute("""
                CREATE TABLE IF NOT EXISTS tenant_workflow_idempotency (
                    tenant_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    run_id TEXT NOT NULL UNIQUE,
                    PRIMARY KEY (tenant_id, idempotency_key),
                    FOREIGN KEY(run_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_workflow_ownership_immutable
                BEFORE UPDATE OF ownership_status, tenant_id, owner_principal_id
                ON workflow_runs
                WHEN OLD.ownership_status IS NOT NEW.ownership_status
                  OR OLD.tenant_id IS NOT NEW.tenant_id
                  OR OLD.owner_principal_id IS NOT NEW.owner_principal_id
                BEGIN
                    SELECT RAISE(ABORT, 'workflow ownership is immutable');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_workflow_owned_insert_requires_identity
                BEFORE INSERT ON workflow_runs
                WHEN (
                    NEW.ownership_status='owned'
                    AND (
                        NEW.tenant_id IS NULL OR trim(NEW.tenant_id)=''
                        OR NEW.tenant_id != trim(NEW.tenant_id)
                        OR length(NEW.tenant_id) > 200
                        OR instr(NEW.tenant_id, char(0)) > 0
                        OR NEW.owner_principal_id IS NULL
                        OR trim(NEW.owner_principal_id)=''
                        OR NEW.owner_principal_id != trim(NEW.owner_principal_id)
                        OR length(NEW.owner_principal_id) > 200
                        OR instr(NEW.owner_principal_id, char(0)) > 0
                    )
                ) OR (
                    NEW.ownership_status='legacy_unassigned'
                    AND (NEW.tenant_id IS NOT NULL OR NEW.owner_principal_id IS NOT NULL)
                )
                BEGIN
                    SELECT RAISE(ABORT, 'workflow ownership identity is required');
                END
            """)
            # Never silently upgrade old rows based on actor IDs or workflow data.
            db.execute("""
                UPDATE workflow_runs
                SET ownership_status='legacy_unassigned', tenant_id=NULL,
                    owner_principal_id=NULL
                WHERE ownership_status IS NULL
                   OR ownership_status NOT IN ('owned', 'legacy_unassigned')
            """)

    @staticmethod
    def _context(context: TaskOwnerContext) -> TaskOwnerContext:
        if type(context) is not TaskOwnerContext:
            raise TypeError("trusted TaskOwnerContext is required.")
        return context

    @staticmethod
    def _internal_key(tenant_id: str, idempotency_key: str) -> str:
        tenant_digest = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()
        key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        # Fits the legacy 200-character key limit and prevents cross-tenant
        # collisions in its historical global UNIQUE constraint.
        return f"tenant:{tenant_digest}:{key_digest}"

    def create(
        self,
        *,
        owner: TaskOwnerContext,
        idempotency_key: str,
        workflow_name: str,
        definition: list[dict[str, Any]],
    ) -> OwnedWorkflowRun:
        owner = self._context(owner)
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key.strip()
            or len(idempotency_key) > _MAX_KEY_CHARS
            or "\x00" in idempotency_key
        ):
            raise ValueError("idempotency_key must be non-empty bounded text.")
        key = idempotency_key.strip()
        name = WorkflowRunStore._validate_name(workflow_name)
        canonical = WorkflowRunStore._validate_definition(definition)
        definition_json = _bounded_json(canonical, _MAX_DEFINITION_BYTES, "definition")
        digest = hashlib.sha256(
            (name + "\n" + definition_json).encode("utf-8")
        ).hexdigest()
        internal_key = self._internal_key(owner.tenant_id, key)
        now = _now()

        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT w.*, i.request_digest AS tenant_request_digest
                FROM tenant_workflow_idempotency i
                JOIN workflow_runs w ON w.run_id=i.run_id
                WHERE i.tenant_id=? AND i.idempotency_key=?
            """, (owner.tenant_id, key)).fetchone()
            if existing is not None:
                if existing["tenant_request_digest"] != digest:
                    raise WorkflowConflict(
                        "idempotency key was already used for a different workflow."
                    )
                if existing["owner_principal_id"] != owner.owner_principal_id:
                    raise PermissionError("task is owned by another principal.")
                return OwnedWorkflowRun(
                    owner.tenant_id, owner.owner_principal_id,
                    self._store._row(existing),
                )

            # The underlying legacy table still has a global UNIQUE key.
            # Detect the vanishingly unlikely hash-key collision with a
            # legacy/manual row and fail closed rather than leaking its record
            # or returning an opaque sqlite IntegrityError.
            occupied = db.execute(
                "SELECT 1 FROM workflow_runs WHERE idempotency_key=?",
                (internal_key,),
            ).fetchone()
            if occupied is not None:
                raise WorkflowConflict(
                    "tenant idempotency namespace conflicts with an existing legacy key."
                )

            run_id = secrets.token_urlsafe(18)
            db.execute("""
                INSERT INTO workflow_runs (
                    run_id, idempotency_key, request_digest, workflow_name,
                    definition_json, state, created_at, updated_at,
                    ownership_status, tenant_id, owner_principal_id
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, 'owned', ?, ?)
            """, (
                run_id, internal_key, digest, name, definition_json, now, now,
                owner.tenant_id, owner.owner_principal_id,
            ))
            db.execute("""
                INSERT INTO tenant_workflow_idempotency (
                    tenant_id, idempotency_key, request_digest, run_id
                ) VALUES (?, ?, ?, ?)
            """, (owner.tenant_id, key, digest, run_id))
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            return OwnedWorkflowRun(
                owner.tenant_id, owner.owner_principal_id,
                self._store._row(row),
            )

    def get(
        self, *, owner: TaskOwnerContext, run_id: str,
    ) -> OwnedWorkflowRun | None:
        owner = self._context(owner)
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be non-empty text.")
        with self._store._connect() as db:
            row = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                return None
            return OwnedWorkflowRun(
                owner.tenant_id, owner.owner_principal_id,
                self._store._row(row),
            )


    def events(
        self,
        *,
        owner: TaskOwnerContext,
        run_id: str,
        after_sequence: int = 0,
        limit: int = 100,
    ):
        """Read events only when the task's persisted tenant and owner match."""
        from automation.task_runtime import TaskEvent

        owner = self._context(owner)
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be non-empty text.")
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence must be a non-negative integer.")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer from 1 to 500.")
        with self._store._connect() as db:
            rows = db.execute("""
                SELECT e.* FROM task_events e
                JOIN workflow_runs w ON w.run_id=e.task_id
                WHERE e.task_id=? AND w.ownership_status='owned'
                  AND w.tenant_id=? AND w.owner_principal_id=?
                  AND e.sequence>?
                ORDER BY e.sequence LIMIT ?
            """, (
                run_id, owner.tenant_id, owner.owner_principal_id,
                after_sequence, limit,
            )).fetchall()
            return [
                TaskEvent(
                    row["event_id"], row["task_id"], row["sequence"],
                    row["kind"], row["actor_id"],
                    json.loads(row["payload_json"]),
                    row["created_at"],
                )
                for row in rows
            ]

    def list(
        self,
        *,
        owner: TaskOwnerContext,
        state: str | None = None,
        limit: int = 50,
    ) -> list[OwnedWorkflowRun]:
        owner = self._context(owner)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if state is not None and state not in {
            "queued", "running", "waiting_approval", "succeeded",
            "failed", "cancelled", "interrupted",
        }:
            raise ValueError("Unknown workflow state.")
        with self._store._connect() as db:
            if state is None:
                rows = db.execute("""
                    SELECT * FROM workflow_runs
                    WHERE ownership_status='owned' AND tenant_id=?
                      AND owner_principal_id=?
                    ORDER BY created_at DESC, run_id DESC LIMIT ?
                """, (owner.tenant_id, owner.owner_principal_id, limit)).fetchall()
            else:
                rows = db.execute("""
                    SELECT * FROM workflow_runs
                    WHERE ownership_status='owned' AND tenant_id=?
                      AND owner_principal_id=? AND state=?
                    ORDER BY created_at DESC, run_id DESC LIMIT ?
                """, (
                    owner.tenant_id, owner.owner_principal_id, state, limit,
                )).fetchall()
            return [
                OwnedWorkflowRun(
                    owner.tenant_id, owner.owner_principal_id,
                    self._store._row(row),
                )
                for row in rows
            ]

    def append_event(
        self,
        *,
        owner: TaskOwnerContext,
        run_id: str,
        kind: str,
        actor_id: str,
        worker_id: str,
        payload: dict[str, Any],
        expected_version: int,
    ):
        """Append an event only under the exact current tenant-owned worker lease."""
        from automation.task_runtime import TaskEvent, _EVENT_KINDS
        owner = self._context(owner)
        if kind not in {"task.progress", "task.artifact"}:
            raise ValueError("tenant append_event only accepts progress or artifact events.")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if actor_id.strip() != worker_id.strip():
            raise PermissionError("event actor must match the current worker identity.")
        if not isinstance(payload, dict):
            raise ValueError("task event payload must be an object.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        payload_json = _bounded_json(payload, 8 * 1024, "task event payload")
        now = _now()
        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("task not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("task version changed; reload before appending an event.")
            from datetime import datetime, timezone
            if row["state"] != "running" or row["lease_owner"] != worker_id.strip():
                raise WorkflowTransitionError("only the current worker may append task events.")
            if not row["lease_expires_at"] or row["lease_expires_at"] < datetime.now(timezone.utc).isoformat():
                raise WorkflowConflict("expired worker lease cannot append events.")
            updated = db.execute("""
                UPDATE workflow_runs SET updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='running'
                  AND lease_owner=? AND lease_expires_at>=?
                  AND ownership_status='owned' AND tenant_id=? AND owner_principal_id=?
            """, (
                now, run_id, expected_version, worker_id.strip(), now,
                owner.tenant_id, owner.owner_principal_id,
            ))
            if updated.rowcount != 1:
                raise WorkflowConflict("task changed concurrently.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
                (run_id,),
            ).fetchone()[0]
            cursor = db.execute("""
                INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (run_id, sequence, kind, actor_id.strip(), payload_json, now))
            return TaskEvent(
                cursor.lastrowid, run_id, sequence, kind, actor_id.strip(),
                json.loads(payload_json), now,
            )

    def approve(
        self,
        *,
        owner: TaskOwnerContext,
        run_id: str,
        actor_id: str,
        session_id: str,
        expected_version: int,
    ) -> OwnedWorkflowRun:
        """Approve one exact tenant-owned queued version and append its audit event."""
        owner = self._context(owner)
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if actor_id.strip() != owner.owner_principal_id:
            raise PermissionError("only the owning principal may approve this task.")
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 512 or "\x00" in session_id:
            raise ValueError("session_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        now = _now()
        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("task not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before approving.")
            if row["state"] != "queued":
                raise WorkflowTransitionError("only queued workflows can be approved.")
            updated = db.execute("""
                UPDATE workflow_runs SET approved_by=?, approved_at=?,
                    approval_digest=request_digest, approved_session_hash=?,
                    updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='queued'
                  AND ownership_status='owned' AND tenant_id=? AND owner_principal_id=?
            """, (
                actor_id.strip(), now, session_hash, now, run_id, expected_version,
                owner.tenant_id, owner.owner_principal_id,
            ))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
                (run_id,),
            ).fetchone()[0]
            payload_json = _bounded_json({"state_version": expected_version + 1}, 8 * 1024, "event payload")
            db.execute("""
                INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at)
                VALUES (?, ?, 'task.approved', ?, ?, ?)
            """, (run_id, sequence, actor_id.strip(), payload_json, now))
            updated_row = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            return OwnedWorkflowRun(
                owner.tenant_id, owner.owner_principal_id, self._store._row(updated_row)
            )
\n

    def cancel(
        self,
        *,
        owner: TaskOwnerContext,
        run_id: str,
        actor_id: str,
        expected_version: int,
        reason: str = "cancelled",
    ) -> OwnedWorkflowRun:
        """Cancel one owned task and append its audit event atomically."""
        owner = self._context(owner)
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if actor_id.strip() != owner.owner_principal_id:
            raise PermissionError("only the owning principal may cancel this task.")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 100 or "\x00" in reason:
            raise ValueError("reason must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        now = _now()
        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("task not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("task version changed; reload before cancelling.")
            if "cancelled" not in {
                "queued": {"running", "cancelled"},
                "running": {"waiting_approval", "succeeded", "failed", "cancelled", "interrupted"},
                "waiting_approval": {"queued", "cancelled"},
                "failed": {"queued", "cancelled"},
                "succeeded": set(), "cancelled": set(), "interrupted": set(),
            }.get(row["state"], set()):
                raise WorkflowTransitionError("task cannot be cancelled from its current state.")
            updated = db.execute("""
                UPDATE workflow_runs SET state='cancelled', error_code='cancelled',
                    updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL
                WHERE run_id=? AND version=? AND state=?
                  AND ownership_status='owned' AND tenant_id=? AND owner_principal_id=?
            """, (
                now, run_id, expected_version, row["state"],
                owner.tenant_id, owner.owner_principal_id,
            ))
            if updated.rowcount != 1:
                raise WorkflowConflict("task changed concurrently.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
                (run_id,),
            ).fetchone()[0]
            payload_json = _bounded_json(
                {"state_version": expected_version + 1, "reason": reason.strip()},
                8 * 1024, "event payload",
            )
            db.execute("""
                INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at)
                VALUES (?, ?, 'task.cancelled', ?, ?, ?)
            """, (run_id, sequence, actor_id.strip(), payload_json, now))
            cancelled = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            return OwnedWorkflowRun(
                owner.tenant_id, owner.owner_principal_id, self._store._row(cancelled)
            )
\n

    def claim_next(
        self,
        *,
        owner: TaskOwnerContext,
        worker_id: str,
        lease_seconds: int = 60,
    ) -> OwnedWorkflowRun | None:
        """Claim the oldest eligible task for this exact tenant/principal scope."""
        owner = self._context(owner)
        if (
            not isinstance(worker_id, str) or not worker_id.strip()
            or len(worker_id) > 200 or "\x00" in worker_id
        ):
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        from datetime import datetime, timedelta, timezone
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Filter approval eligibility in SQLite rather than scanning only
            # the first 100 queued rows. Otherwise a large prefix of
            # approval-gated tasks could starve later eligible work.
            candidate = db.execute("""
                SELECT candidate.* FROM workflow_runs AS candidate
                WHERE candidate.ownership_status='owned'
                  AND candidate.tenant_id=? AND candidate.owner_principal_id=?
                  AND candidate.state='queued'
                  AND (
                    NOT EXISTS (
                      SELECT 1 FROM json_each(candidate.definition_json) AS step
                      WHERE COALESCE(
                        json_extract(step.value, '$.requires_approval'), 1
                      ) != 0
                    )
                    OR (
                      candidate.approved_by IS NOT NULL
                      AND candidate.approved_at IS NOT NULL
                      AND candidate.approved_session_hash IS NOT NULL
                      AND candidate.approval_digest=candidate.request_digest
                    )
                  )
                ORDER BY candidate.created_at, candidate.run_id
                LIMIT 1
            """, (owner.tenant_id, owner.owner_principal_id)).fetchone()
            if candidate is None:
                return None
            changed = db.execute("""
                UPDATE workflow_runs SET state='running', updated_at=?,
                    version=version+1, attempts=attempts+1, lease_owner=?,
                    lease_expires_at=?
                WHERE run_id=? AND version=? AND state='queued'
                  AND ownership_status='owned' AND tenant_id=?
                  AND owner_principal_id=?
            """, (
                now, worker_id.strip(), expires, candidate["run_id"],
                candidate["version"], owner.tenant_id, owner.owner_principal_id,
            ))
            if changed.rowcount != 1:
                raise WorkflowConflict("tenant task was claimed concurrently.")
            claimed = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (
                candidate["run_id"], owner.tenant_id, owner.owner_principal_id,
            )).fetchone()
            return OwnedWorkflowRun(
                owner.tenant_id, owner.owner_principal_id,
                self._store._row(claimed),
            )
\n

    def renew_lease(
        self,
        *,
        owner: TaskOwnerContext,
        run_id: str,
        worker_id: str,
        expected_version: int,
        lease_seconds: int = 60,
    ) -> OwnedWorkflowRun:
        """Renew only this task owner's current, unexpired worker lease."""
        owner = self._context(owner)
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        from datetime import datetime, timedelta, timezone
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("task not found.")
            if row["state"] != "running" or row["lease_owner"] != worker_id.strip():
                raise WorkflowTransitionError("only the current worker may renew this task lease.")
            if row["version"] != expected_version:
                raise WorkflowConflict("task version changed; reload before renewing.")
            if not row["lease_expires_at"] or row["lease_expires_at"] < now:
                raise WorkflowConflict("expired task lease cannot be renewed.")
            changed = db.execute("""
                UPDATE workflow_runs SET lease_expires_at=?, updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='running'
                  AND ownership_status='owned' AND tenant_id=?
                  AND owner_principal_id=? AND lease_owner=? AND lease_expires_at>=?
            """, (
                expires, now, run_id, expected_version, owner.tenant_id,
                owner.owner_principal_id, worker_id.strip(), now,
            ))
            if changed.rowcount != 1:
                raise WorkflowConflict("task lease changed concurrently or expired.")
            renewed = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            return OwnedWorkflowRun(
                owner.tenant_id, owner.owner_principal_id, self._store._row(renewed)
            )

    def finish(
        self,
        *,
        owner: TaskOwnerContext,
        run_id: str,
        worker_id: str,
        expected_version: int,
        state: str,
        actor_id: str,
        result: dict[str, Any] | list[Any] | None = None,
        error_code: str | None = None,
    ) -> OwnedWorkflowRun:
        """Complete or fail a task only under its live owner-scoped worker lease."""
        owner = self._context(owner)
        if state not in {"succeeded", "failed"}:
            raise ValueError("state must be succeeded or failed.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if state == "failed" and (
            not isinstance(error_code, str) or not error_code
            or len(error_code) > 100
            or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for ch in error_code)
        ):
            raise ValueError("failed tasks require a bounded error_code.")
        if state == "succeeded" and error_code is not None:
            raise ValueError("successful tasks cannot include an error_code.")
        result_json = None if result is None else _bounded_json(result, 16 * 1024, "result")
        now = _now()
        event_kind = "task.completed" if state == "succeeded" else "task.failed"
        event_payload = {"state_version": expected_version + 1}
        if error_code is not None:
            event_payload["error_code"] = error_code
        payload_json = _bounded_json(event_payload, 8 * 1024, "event payload")
        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("task not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("task version changed; reload before finishing.")
            if row["state"] != "running" or row["lease_owner"] != worker_id.strip():
                raise WorkflowTransitionError("only the current worker may finish a running task.")
            if not row["lease_expires_at"] or row["lease_expires_at"] < now:
                raise WorkflowConflict("expired worker lease cannot finish task.")
            changed = db.execute("""
                UPDATE workflow_runs SET state=?, result_json=?, error_code=?,
                    updated_at=?, version=version+1, lease_owner=NULL,
                    lease_expires_at=NULL
                WHERE run_id=? AND version=? AND state='running'
                  AND ownership_status='owned' AND tenant_id=?
                  AND owner_principal_id=? AND lease_owner=? AND lease_expires_at>=?
            """, (
                state, result_json, error_code, now, run_id, expected_version,
                owner.tenant_id, owner.owner_principal_id, worker_id.strip(), now,
            ))
            if changed.rowcount != 1:
                raise WorkflowConflict("task lease changed concurrently or expired.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
                (run_id,),
            ).fetchone()[0]
            db.execute("""
                INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (run_id, sequence, event_kind, actor_id.strip(), payload_json, now))
            finished = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            return OwnedWorkflowRun(
                owner.tenant_id, owner.owner_principal_id, self._store._row(finished)
            )
\n

    def recover_expired(
        self,
        *,
        owner: TaskOwnerContext,
        actor_id: str,
        authorize: Callable[[str, str, str], bool],
        limit: int = 50,
    ) -> list[OwnedWorkflowRun]:
        """Interrupt only expired leases belonging to this exact tenant/principal."""
        owner = self._context(owner)
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if not callable(authorize):
            raise TypeError("authorize must be callable.")
        now = _now()
        recovered: list[OwnedWorkflowRun] = []
        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""
                SELECT * FROM workflow_runs
                WHERE ownership_status='owned' AND tenant_id=?
                  AND owner_principal_id=? AND state='running'
                  AND lease_expires_at IS NOT NULL AND lease_expires_at < ?
                ORDER BY lease_expires_at, run_id LIMIT ?
            """, (owner.tenant_id, owner.owner_principal_id, now, limit)).fetchall()
            for row in rows:
                # Recovery is a privileged service operation, not an owner action.
                # Authorize each exact task immediately before its state mutation.
                if authorize(actor_id.strip(), "task:lease:recover", row["run_id"]) is not True:
                    raise PermissionError("expired task recovery is not authorized.")
                changed = db.execute("""
                    UPDATE workflow_runs SET state='interrupted',
                        error_code='lease_expired', updated_at=?, version=version+1,
                        lease_owner=NULL, lease_expires_at=NULL
                    WHERE run_id=? AND version=? AND state='running'
                      AND ownership_status='owned' AND tenant_id=?
                      AND owner_principal_id=? AND lease_expires_at < ?
                """, (
                    now, row["run_id"], row["version"], owner.tenant_id,
                    owner.owner_principal_id, now,
                ))
                if changed.rowcount != 1:
                    continue
                sequence = db.execute(
                    "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
                    (row["run_id"],),
                ).fetchone()[0]
                payload_json = _bounded_json({
                    "state": "interrupted",
                    "error_code": "lease_expired",
                    "automatic_replay": False,
                    "state_version": row["version"] + 1,
                }, 8 * 1024, "event payload")
                db.execute("""
                    INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at)
                    VALUES (?, ?, 'task.interrupted', ?, ?, ?)
                """, (row["run_id"], sequence, actor_id.strip(), payload_json, now))
                updated = db.execute("""
                    SELECT * FROM workflow_runs
                    WHERE run_id=? AND ownership_status='owned'
                      AND tenant_id=? AND owner_principal_id=?
                """, (row["run_id"], owner.tenant_id, owner.owner_principal_id)).fetchone()
                recovered.append(OwnedWorkflowRun(
                    owner.tenant_id, owner.owner_principal_id, self._store._row(updated)
                ))
        return recovered
\n

    def recover_expired_task(
        self,
        *,
        owner: TaskOwnerContext,
        run_id: str,
        actor_id: str,
        expected_version: int,
        authorize: Callable[[str, str, str], bool],
    ) -> OwnedWorkflowRun:
        """Recover exactly one expired tenant task under an immediate CAS transaction."""
        owner = self._context(owner)
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 128 or "\\x00" in run_id:
            raise ValueError("run_id must be non-empty bounded text.")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if not callable(authorize):
            raise TypeError("authorize must be callable.")
        now = _now()
        with self._store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (run_id.strip(), owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("tenant workflow task not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("task version changed before exact recovery.")
            if (
                row["state"] != "running"
                or row["lease_expires_at"] is None
                or row["lease_expires_at"] >= now
            ):
                raise WorkflowConflict("the exact task does not have an expired running lease.")
            if authorize(actor_id.strip(), "task:lease:recover", row["run_id"]) is not True:
                raise PermissionError("expired task recovery is not authorized.")
            changed = db.execute("""
                UPDATE workflow_runs SET state='interrupted',
                    error_code='lease_expired', updated_at=?, version=version+1,
                    lease_owner=NULL, lease_expires_at=NULL
                WHERE run_id=? AND version=? AND state='running'
                  AND ownership_status='owned' AND tenant_id=?
                  AND owner_principal_id=? AND lease_expires_at < ?
            """, (
                now, row["run_id"], row["version"], owner.tenant_id,
                owner.owner_principal_id, now,
            ))
            if changed.rowcount != 1:
                raise WorkflowConflict("task lease changed during exact recovery.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
                (row["run_id"],),
            ).fetchone()[0]
            payload_json = _bounded_json({
                "state": "interrupted",
                "error_code": "lease_expired",
                "automatic_replay": False,
                "state_version": row["version"] + 1,
            }, 8 * 1024, "event payload")
            db.execute("""
                INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at)
                VALUES (?, ?, 'task.interrupted', ?, ?, ?)
            """, (row["run_id"], sequence, actor_id.strip(), payload_json, now))
            updated = db.execute("""
                SELECT * FROM workflow_runs
                WHERE run_id=? AND ownership_status='owned'
                  AND tenant_id=? AND owner_principal_id=?
            """, (row["run_id"], owner.tenant_id, owner.owner_principal_id)).fetchone()
            return OwnedWorkflowRun(
                owner.tenant_id, owner.owner_principal_id, self._store._row(updated)
            )
