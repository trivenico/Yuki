"""Unified task facade over Yuki's durable workflow journal.

This service records task state and progress; it does not execute arbitrary
code or automatically replay work after an expired worker lease.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re
from typing import Any, Callable

from automation.workflow_store import WorkflowConflict, WorkflowRun, WorkflowRunStore, WorkflowTransitionError

_EVENT_KINDS = frozenset({"task.created", "task.approved", "task.progress", "task.artifact", "task.completed", "task.failed", "task.cancelled", "task.interrupted"})
_CODE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_MAX_RETRY_GENERATIONS = 3


@dataclass(frozen=True)
class TaskEvent:
    event_id: int
    task_id: str
    sequence: int
    kind: str
    actor_id: str
    payload: dict[str, Any]
    created_at: str


@dataclass(frozen=True)
class TaskSummary:
    """Redacted task metadata for authorized dashboard listings."""
    task_id: str
    name: str
    state: str
    version: int
    attempts: int
    created_at: str
    updated_at: str
    lease_owner: str | None
    lease_expires_at: str | None


@dataclass(frozen=True)
class TaskRecord:
    task_id: str
    name: str
    state: str
    steps: list[dict[str, Any]]
    result: dict[str, Any] | list[Any] | None
    error_code: str | None
    version: int
    attempts: int
    created_at: str
    updated_at: str
    lease_owner: str | None
    lease_expires_at: str | None


class TaskRuntime:
    """Task-oriented API with idempotent enqueue and versioned progress events."""

    def __init__(self, store: WorkflowRunStore, *, authorize: Callable[[str, str, str], bool] | None = None):
        if not isinstance(store, WorkflowRunStore):
            raise TypeError("store must be a WorkflowRunStore.")
        if authorize is not None and not callable(authorize):
            raise TypeError("authorize must be callable.")
        self.store = store
        self.authorize = authorize

    @staticmethod
    def _actor(actor_id: str) -> str:
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        return actor_id.strip()

    def _allowed(self, actor: str, action: str, task_id: str) -> bool:
        if self.authorize is None:
            return False
        try:
            return self.authorize(actor, action, task_id) is True
        except Exception:
            return False

    def _task_allowed(self, actor: str, action: str, task_id: str) -> bool:
        """Require persisted ownership unless the host grants explicit cross-owner access."""
        if self._allowed(actor, action + ":any", task_id):
            return True
        if not self._allowed(actor, action, task_id):
            return False
        try:
            run = self.store.get(task_id)
            return (
                run is not None
                and run.owner_hash is not None
                and run.owner_hash == self.store.owner_digest(actor)
            )
        except Exception:
            # Authorization must fail closed if persistence cannot be checked.
            return False

    @staticmethod
    def _record(run: WorkflowRun) -> TaskRecord:
        return TaskRecord(run.run_id, run.workflow_name, run.state, run.definition, run.result,
                          run.error_code, run.version, run.attempts, run.created_at, run.updated_at,
                          run.lease_owner, run.lease_expires_at)

    @staticmethod
    def _owner_scoped_key(owner_hash: str, key: str) -> str:
        """Namespace caller idempotency keys without leaking owner identifiers."""
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return f"owner:{owner_hash}:{digest}"

    def enqueue(self, *, actor_id: str, idempotency_key: str, name: str, steps: list[dict[str, Any]]) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:create", ""):
            raise PermissionError("task creation is not authorized.")
        owner_hash = self.store.owner_digest(actor)
        scoped_key = self._owner_scoped_key(owner_hash, idempotency_key)
        run = self.store.create(
            idempotency_key=scoped_key, workflow_name=name,
            definition=steps, owner_hash=owner_hash,
            event_actor_id=actor,
            event_payload={"name": name.strip(), "step_count": len(steps)},
        )
        return self._record(run)

    def list_tasks(
        self, *, actor_id: str, state: str | None = None, limit: int = 50,
    ) -> list[TaskRecord]:
        """List recent tasks for an explicitly authorized supervisor/dashboard.

        Listing is a separate capability from reading a known task ID because it
        exposes task existence and metadata across the runtime. Results are newest
        first and bounded by the store to at most 100 records.
        """
        actor = self._actor(actor_id)
        if self._allowed(actor, "task:list:any", ""):
            runs = self.store.list_runs(state=state, limit=limit)
        elif self._allowed(actor, "task:list", ""):
            runs = self.store.list_for_owner(owner_id=actor, state=state, limit=limit)
        else:
            raise PermissionError("task listing is not authorized.")
        return [self._record(run) for run in runs]

    def list_task_summaries(
        self, *, actor_id: str, state: str | None = None, limit: int = 50,
    ) -> list[TaskSummary]:
        """List redacted task metadata without exposing definitions or results.

        Requires the dedicated task:list capability. A caller must separately
        hold task:read for any task detail or event stream it subsequently opens.
        """
        actor = self._actor(actor_id)
        if self._allowed(actor, "task:list:any", ""):
            runs = self.store.list_runs(state=state, limit=limit)
        elif self._allowed(actor, "task:list", ""):
            runs = self.store.list_for_owner(owner_id=actor, state=state, limit=limit)
        else:
            raise PermissionError("task listing is not authorized.")
        return [
            TaskSummary(
                task_id=run.run_id,
                name=run.workflow_name,
                state=run.state,
                version=run.version,
                attempts=run.attempts,
                created_at=run.created_at,
                updated_at=run.updated_at,
                lease_owner=run.lease_owner,
                lease_expires_at=run.lease_expires_at,
            )
            for run in runs
        ]

    def get(self, *, actor_id: str, task_id: str) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:read", task_id):
            raise PermissionError("task read is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        return self._record(run)

    def get_by_idempotency_key(
        self, *, actor_id: str, idempotency_key: str,
    ) -> TaskRecord | None:
        """Resolve an owner's prior enqueue for crash/cancellation reconciliation.

        This is a known-key lookup, not task listing. The caller must hold the
        ordinary task:read capability and the store enforces the actor's owner hash.
        """
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:read", ""):
            raise PermissionError("task read is not authorized.")
        run = self.store.get_by_idempotency_key_for_owner(
            idempotency_key, owner_id=actor,
        )
        return self._record(run) if run is not None else None

    def approve(self, *, actor_id: str, task_id: str, session_id: str, expected_version: int) -> TaskRecord:
        """Approve the exact queued workflow version for the authenticated session."""
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:approve", task_id):
            raise PermissionError("task approval is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        approved = self.store.approve_with_event(
            task_id, actor_id=actor, session_id=session_id,
            expected_version=expected_version,
        )
        return self._record(approved)

    def revoke_session_approvals(self, session_id: str) -> list[TaskRecord]:
        """Cancel queued and in-flight tasks whose approval was granted by the exact revoked session."""
        import hashlib
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 512 or chr(0) in session_id:
            raise ValueError("session_id must be non-empty bounded text.")
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        # Commit the revocation marker before scanning. claim_next and approve
        # share SQLite's write lock, so a concurrent worker either claims first
        # (and is then cancelled below) or observes the marker and cannot claim.
        self.store.revoke_approval_session(session_hash)
        revoked: list[TaskRecord] = []
        # Page by stable creation cursor, not a fixed recent-task window. Only
        # queued tasks approved by this exact session are ever considered.
        cursor: tuple[str, str] | None = None
        while True:
            page = self.store.list_queued_approved_by_session(session_hash, limit=100, after=cursor)
            if not page:
                break
            for run in page:
                cursor = (run.created_at, run.run_id)
                if not run.approved_by or not self._allowed(run.approved_by, "task:cancel", run.run_id):
                    continue
                try:
                    cancelled = self.store.transition_with_event(
                        run.run_id, expected_version=run.version,
                        to_state="cancelled", error_code="session_revoked",
                        event_kind="task.cancelled", actor_id=run.approved_by,
                        event_payload={
                            "state_version": run.version + 1,
                            "reason": "session_revoked",
                            "prior_state": run.state,
                        },
                        # Running work is fenced by its exact live lease. If the
                        # lease expired or changed, recovery—not logout—owns it.
                        expected_lease_owner=run.lease_owner if run.state == "running" else None,
                    )
                except WorkflowConflict:
                    # A concurrent worker/state change won the race; never
                    # overwrite it with a stale logout cancellation.
                    continue
                revoked.append(self._record(cancelled))
        return revoked

    def events(
        self, *, actor_id: str, task_id: str, after_sequence: int = 0, limit: int = 100,
    ) -> list[TaskEvent]:
        """Read a bounded page of the authorized task event stream.

        Clients can poll incrementally by passing the last observed event sequence
        as after_sequence. Event payloads remain behind task:read authorization.
        """
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:read", task_id):
            raise PermissionError("task event read is not authorized.")
        return self.store.list_task_events(
            task_id, after_sequence=after_sequence, limit=limit,
        )

    def record_progress(self, *, actor_id: str, task_id: str, expected_version: int,
                        message: str, percent: int | None = None) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:progress", task_id):
            raise PermissionError("task progress update is not authorized.")
        if not isinstance(message, str) or not message.strip() or len(message) > 1000 or "\x00" in message:
            raise ValueError("message must be non-empty bounded text.")
        if percent is not None and (type(percent) is not int or not 0 <= percent <= 100):
            raise ValueError("percent must be an integer from 0 to 100.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        if run.state != "running":
            raise WorkflowTransitionError("progress can only be recorded for a running task.")
        self.store.append_task_event(task_id, kind="task.progress", actor_id=actor,
                                     payload={"message": message.strip(), "percent": percent},
                                     expected_version=expected_version)
        return self._record(self.store.get(task_id))

    def renew_lease(
        self, *, actor_id: str, task_id: str, worker_id: str,
        expected_version: int, lease_seconds: int = 60,
    ) -> TaskRecord:
        """Renew the current worker lease with authorization and compare-and-swap."""
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:lease:renew", task_id):
            raise PermissionError("task lease renewal is not authorized.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        renewed = self.store.renew_lease(
            task_id, worker_id=worker_id.strip(),
            expected_version=expected_version, lease_seconds=lease_seconds,
        )
        return self._record(renewed)

    def record_artifact(self, *, actor_id: str, task_id: str, expected_version: int,
                        artifact_type: str, reference: str, metadata: dict[str, Any] | None = None) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:artifact", task_id):
            raise PermissionError("task artifact update is not authorized.")
        if not isinstance(artifact_type, str) or not _CODE.fullmatch(artifact_type):
            raise ValueError("artifact_type must be a bounded identifier.")
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 2000 or "\x00" in reference:
            raise ValueError("reference must be non-empty bounded text.")
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be an object.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        if run.state != "running":
            raise WorkflowTransitionError("artifacts can only be attached to a running task.")
        self.store.append_task_event(task_id, kind="task.artifact", actor_id=actor,
                                     payload={"artifact_type": artifact_type, "reference": reference.strip(),
                                              "metadata": metadata},
                                     expected_version=expected_version)
        return self._record(self.store.get(task_id))

    def complete(self, *, actor_id: str, task_id: str, expected_version: int,
                 worker_id: str, result: dict[str, Any] | list[Any]) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:complete", task_id):
            raise PermissionError("task completion is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        if (not isinstance(worker_id, str) or not worker_id.strip()
                or len(worker_id) > 200 or "\x00" in worker_id):
            raise ValueError("worker_id must be non-empty bounded text.")
        if run.state != "running" or run.lease_owner != worker_id.strip():
            raise WorkflowTransitionError("only the current worker may complete a running task.")
        if not run.lease_expires_at:
            raise WorkflowConflict("task has no active worker lease.")
        try:
            lease_expires_at = datetime.fromisoformat(run.lease_expires_at)
        except (TypeError, ValueError) as exc:
            raise WorkflowConflict("task worker lease is invalid.") from exc
        if lease_expires_at.tzinfo is None or lease_expires_at <= datetime.now(timezone.utc):
            raise WorkflowConflict("expired lease cannot complete task.")
        completed = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="succeeded",
            result=result, event_kind="task.completed", actor_id=actor,
            event_payload={"state_version": expected_version + 1},
            expected_lease_owner=worker_id.strip(),
        )
        return self._record(completed)

    def fail(self, *, actor_id: str, task_id: str, expected_version: int,
             worker_id: str, error_code: str) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:fail", task_id):
            raise PermissionError("task failure update is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        if (not isinstance(worker_id, str) or not worker_id.strip()
                or len(worker_id) > 200 or "\x00" in worker_id):
            raise ValueError("worker_id must be non-empty bounded text.")
        if run.state != "running" or run.lease_owner != worker_id.strip():
            raise WorkflowTransitionError("only the current worker may fail a running task.")
        if not run.lease_expires_at:
            raise WorkflowConflict("task has no active worker lease.")
        try:
            lease_expires_at = datetime.fromisoformat(run.lease_expires_at)
        except (TypeError, ValueError) as exc:
            raise WorkflowConflict("task worker lease is invalid.") from exc
        if lease_expires_at.tzinfo is None or lease_expires_at <= datetime.now(timezone.utc):
            raise WorkflowConflict("expired lease cannot fail task.")
        if not isinstance(error_code, str) or not _CODE.fullmatch(error_code):
            raise ValueError("error_code must be a bounded identifier.")
        failed = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="failed",
            error_code=error_code, event_kind="task.failed", actor_id=actor,
            event_payload={"error_code": error_code, "state_version": expected_version + 1},
            expected_lease_owner=worker_id.strip(),
        )
        return self._record(failed)



    def _retry_generation(self, run: WorkflowRun) -> int:
        """Count retry ancestry from durable creation events; reject corrupt cycles."""
        depth = 0
        current = run
        visited = {run.run_id}
        while depth <= _MAX_RETRY_GENERATIONS:
            events = self.store.list_task_events(current.run_id, limit=100)
            creation = next((event for event in events if event.kind == "task.created"), None)
            if creation is None:
                raise WorkflowTransitionError(
                    "retry creation evidence is missing; manual review is required."
                )
            parent_id = creation.payload.get("retry_of")
            if parent_id is None:
                return depth
            if (not isinstance(parent_id, str) or not parent_id.strip()
                    or parent_id in visited):
                raise WorkflowTransitionError("retry lineage is invalid; manual review is required.")
            parent = self.store.get(parent_id)
            if parent is None:
                raise WorkflowTransitionError("retry lineage is incomplete; manual review is required.")
            visited.add(parent_id)
            depth += 1
            current = parent
        return depth

    def retry_failed(self, *, actor_id: str, task_id: str, expected_version: int) -> TaskRecord:
        """Explicitly enqueue a fresh task from failed/interrupted work; never replay in place.

        The caller must be separately authorized for task:retry. The new run receives
        a distinct idempotency key and fresh approval state, so approval-required work
        must be approved again before a worker can claim it.
        """
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:retry", task_id):
            raise PermissionError("task retry is not authorized.")
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200:
            raise ValueError("task_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        original = self.store.get(task_id)
        if original is None:
            raise KeyError("task not found.")
        if original.version != expected_version:
            raise WorkflowConflict("task version changed; reload before retrying.")
        if original.state not in {"failed", "interrupted"}:
            raise WorkflowTransitionError("only failed or interrupted tasks can be retried.")
        # Specialist dispatches must be recreated through the coordinator so a
        # retry cannot silently bind old work to a newly activated manifest version.
        if original.workflow_name.startswith("agent-"):
            raise WorkflowTransitionError(
                "specialist tasks must be redispatched through the coordinator."
            )
        if self._retry_generation(original) >= _MAX_RETRY_GENERATIONS:
            raise WorkflowTransitionError("retry_limit_exceeded")
        # A stable key makes duplicate submissions for the same observed version idempotent.
        # New retries must always enter the owner-scoped namespace. Legacy
        # unowned tasks are assigned to the explicitly authorized retrying actor;
        # existing owned tasks retain their original owner.
        retry_owner_hash = original.owner_hash or self.store.owner_digest(actor)
        retry_key = self._owner_scoped_key(
            retry_owner_hash, f"retry:{original.run_id}:{expected_version}",
        )
        retried = self.store.create(
            idempotency_key=retry_key,
            workflow_name=original.workflow_name,
            definition=original.definition,
            owner_hash=retry_owner_hash,
            event_actor_id=actor,
            event_payload={
                "name": original.workflow_name,
                "step_count": len(original.definition),
                "retry_of": original.run_id,
                "source_state": original.state,
                "source_version": original.version,
                "approval_required": self.store._requires_approval(original.definition),
            },
        )
        return self._record(retried)

    def recover_expired(self, *, actor_id: str, limit: int = 50) -> list[TaskRecord]:
        """Mark expired worker leases interrupted and journal each recovery; never replay them."""
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:recover", ""):
            raise PermissionError("task recovery is not authorized.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        interrupted = self.store.recover_expired_with_events(actor_id=actor, limit=limit)
        return [self._record(run) for run in interrupted]

    def cancel(self, *, actor_id: str, task_id: str, expected_version: int) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._task_allowed(actor, "task:cancel", task_id):
            raise PermissionError("task cancellation is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        cancelled = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="cancelled",
            error_code="cancelled", event_kind="task.cancelled", actor_id=actor,
            event_payload={"state_version": expected_version + 1},
        )
        return self._record(cancelled)
