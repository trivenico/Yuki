"""Unified task facade over Yuki's durable workflow journal.

This service records task state and progress; it does not execute arbitrary
code or automatically replay work after an expired worker lease.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
import hashlib
import json
import math
from typing import Any, Callable

from automation.agent_execution_spec import AgentExecutionSpec
from automation.workflow_store import WorkflowConflict, WorkflowRun, WorkflowRunStore, WorkflowTransitionError

_EVENT_KINDS = frozenset({
    "task.created", "task.approved", "task.progress", "task.artifact",
    "task.completed", "task.failed", "task.cancelled", "task.interrupted",
    "task.sandbox.started", "task.sandbox.completed",
    "task.sandbox.failed", "task.sandbox.cancelled", "task.evidence.registered",
})
_CODE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")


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
    owner_id: str | None
    agent_execution_spec_id: str | None
    agent_execution_spec_sha256: str | None


class TaskRuntime:
    """Task-oriented API with idempotent enqueue and versioned progress events."""

    def __init__(self, store: WorkflowRunStore, *, authorize: Callable[[str, str, str], bool] | None = None,
                 execution_spec_resolver: Callable[[str], AgentExecutionSpec] | None = None):
        if not isinstance(store, WorkflowRunStore):
            raise TypeError("store must be a WorkflowRunStore.")
        if authorize is not None and not callable(authorize):
            raise TypeError("authorize must be callable.")
        self.store = store
        if execution_spec_resolver is not None and not callable(execution_spec_resolver):
            raise TypeError("execution_spec_resolver must be callable.")
        self.authorize = authorize
        self.execution_spec_resolver = execution_spec_resolver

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

    @staticmethod
    def _record(run: WorkflowRun) -> TaskRecord:
        return TaskRecord(run.run_id, run.workflow_name, run.state, run.definition, run.result,
                          run.error_code, run.version, run.attempts, run.created_at, run.updated_at,
                          run.lease_owner, run.lease_expires_at, run.owner_id,
                          run.agent_execution_spec_id, run.agent_execution_spec_sha256)

    def enqueue(self, *, actor_id: str, idempotency_key: str, name: str, steps: list[dict[str, Any]],
                agent_execution_spec_id: str | None = None) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:create", ""):
            raise PermissionError("task creation is not authorized.")
        if agent_execution_spec_id is not None:
            if self.execution_spec_resolver is None:
                raise PermissionError("a trusted execution-spec registry is required.")
            try:
                resolved_spec = self.execution_spec_resolver(agent_execution_spec_id)
            except Exception as exc:
                raise PermissionError("execution specification could not be resolved.") from exc
            if (
                not isinstance(resolved_spec, AgentExecutionSpec)
                or resolved_spec.spec_id != agent_execution_spec_id
            ):
                raise PermissionError("execution specification is not registered under that identity.")
        spec_digest = None
        if agent_execution_spec_id is not None:
            canonical_spec = json.dumps(
                resolved_spec.to_dict(), ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
            spec_digest = hashlib.sha256(canonical_spec).hexdigest()
        run = self.store.create(
            idempotency_key=idempotency_key, workflow_name=name, definition=steps,
            owner_id=actor, agent_execution_spec_id=agent_execution_spec_id,
            agent_execution_spec_sha256=spec_digest,
        )
        existing = self.store.list_task_events(run.run_id, limit=1)
        if not existing:
            self.store.append_task_event(run.run_id, kind="task.created", actor_id=actor,
                                         payload={"name": run.workflow_name, "step_count": len(run.definition)},
                                         expected_version=run.version)
        return self._record(self.store.get(run.run_id))

    def list_tasks(
        self, *, actor_id: str, state: str | None = None, limit: int = 50,
    ) -> list[TaskRecord]:
        """List recent tasks for an explicitly authorized supervisor/dashboard.

        Listing is a separate capability from reading a known task ID because it
        exposes task existence and metadata across the runtime. Results are newest
        first and bounded by the store to at most 100 records.
        """
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:list", ""):
            raise PermissionError("task listing is not authorized.")
        return [self._record(run) for run in self.store.list_runs(state=state, limit=limit)]

    def list_task_summaries(
        self, *, actor_id: str, state: str | None = None, limit: int = 50,
    ) -> list[TaskSummary]:
        """List redacted task metadata without exposing definitions or results.

        Requires the dedicated task:list capability. A caller must separately
        hold task:read for any task detail or event stream it subsequently opens.
        """
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:list", ""):
            raise PermissionError("task listing is not authorized.")
        runs = self.store.list_runs(state=state, limit=limit)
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
        if not self._allowed(actor, "task:read", task_id):
            raise PermissionError("task read is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        return self._record(run)

    def approve(self, *, actor_id: str, task_id: str, session_id: str, expected_version: int) -> TaskRecord:
        """Approve the exact queued workflow version for the authenticated session."""
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:approve", task_id):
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
        """Cancel queued tasks whose approval was granted by the exact revoked session."""
        import hashlib
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 512 or chr(0) in session_id:
            raise ValueError("session_id must be non-empty bounded text.")
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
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
                        event_payload={"state_version": run.version + 1, "reason": "session_revoked"},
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
        if not self._allowed(actor, "task:read", task_id):
            raise PermissionError("task event read is not authorized.")
        return self.store.list_task_events(
            task_id, after_sequence=after_sequence, limit=limit,
        )

    def record_progress(self, *, actor_id: str, task_id: str, expected_version: int,
                        message: str, percent: int | None = None) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:progress", task_id):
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

    def claim_next(self, *, actor_id: str, worker_id: str, lease_seconds: int = 60) -> TaskRecord | None:
        """Authorize a specialist worker claim for ordinary, non-executable tasks."""
        actor = self._actor(actor_id)
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if not self._allowed(actor, "task:claim", ""):
            raise PermissionError("task claim is not authorized.")
        run = self.store.claim_next(worker_id=worker_id.strip(), lease_seconds=lease_seconds)
        return None if run is None else self._record(run)

    def claim_task(
        self, *, actor_id: str, task_id: str, worker_id: str, lease_seconds: int = 60,
    ) -> TaskRecord:
        """Authorize and claim one exact ordinary task after external scope validation."""
        actor = self._actor(actor_id)
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if not self._allowed(actor, "task:claim", task_id):
            raise PermissionError("task claim is not authorized.")
        run = self.store.claim_task(
            task_id, worker_id=worker_id.strip(), lease_seconds=lease_seconds,
        )
        return self._record(run)

    def claim_mission_task(
        self, *, missions, actor_id: str, owner_id: str, mission_id: str,
        subtask_id: str, specialist_id: str, task_id: str, worker_id: str,
        lease_seconds: int = 60,
    ) -> TaskRecord:
        """Claim a task only while its durable mission assignment remains eligible."""
        from automation.mission_store import MissionStore

        actor = self._actor(actor_id)
        if not isinstance(missions, MissionStore) or missions.database_path != self.store.database_path:
            raise ValueError("mission and task stores must share the exact workflow database")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be bounded non-empty text")
        if not self._allowed(actor, "task:claim", task_id):
            raise PermissionError("task claim is not authorized")
        claimed = missions._claim_assigned_task(
            mission_id=mission_id, owner_id=owner_id, subtask_id=subtask_id,
            specialist_id=specialist_id, task_id=task_id,
            worker_id=worker_id.strip(), lease_seconds=lease_seconds,
        )
        return self._record(claimed)

    def claim_mission_executable_task(
        self, *, missions, actor_id: str, owner_id: str, mission_id: str,
        subtask_id: str, specialist_id: str, task_id: str,
        worker_id: str, lease_seconds: int = 90,
    ) -> TaskRecord:
        """Claim one exact executable task through the mission's atomic gate."""
        from automation.mission_store import MissionStore

        actor = self._actor(actor_id)
        if not isinstance(missions, MissionStore) or missions.database_path != self.store.database_path:
            raise ValueError("mission and task stores must share the exact workflow database")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\\x00" in worker_id:
            raise ValueError("worker_id must be bounded non-empty text")
        if worker_id.strip() != actor:
            raise PermissionError("executable worker identity must match the authenticated actor")
        if not self._allowed(actor, "task:claim", task_id):
            raise PermissionError("mission executable task claim is not authorized")
        if self.execution_spec_resolver is None:
            raise PermissionError("mission executable tasks require a trusted execution-spec registry")

        def validate_spec(spec_id: str, expected_digest: str, required: tuple[str, ...]) -> tuple[bool, bool]:
            try:
                registered = self.execution_spec_resolver(spec_id)
                if (
                    not isinstance(registered, AgentExecutionSpec)
                    or registered.spec_id != spec_id
                    or registered.role != specialist_id
                ):
                    return False, True
                actual_digest = hashlib.sha256(json.dumps(
                    registered.to_dict(), ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                ).encode("utf-8")).hexdigest()
                if registered.approval_policy == "per_action":
                    return False, True
                return (
                    actual_digest == expected_digest
                    and set(required).issubset(set(registered.capabilities)),
                    registered.approval_policy == "required",
                )
            except Exception:
                return False, True

        claimed = missions._claim_assigned_executable_task(
            mission_id=mission_id, owner_id=owner_id, subtask_id=subtask_id,
            specialist_id=specialist_id, task_id=task_id,
            worker_id=worker_id.strip(), spec_validator=validate_spec,
            lease_seconds=lease_seconds,
        )
        return self._record(claimed)

    def claim_next_executable(self, *, actor_id: str, worker_id: str, lease_seconds: int = 60) -> TaskRecord | None:
        """Authorize a worker claim and select only identity-bound executable tasks."""
        actor = self._actor(actor_id)
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if not self._allowed(actor, "task:claim", ""):
            raise PermissionError("executable task claim is not authorized.")
        if worker_id.strip() != actor:
            raise PermissionError("executable worker identity must match the authenticated actor.")
        if self.execution_spec_resolver is None:
            raise PermissionError("executable workers require a trusted execution-spec registry.")

        def spec_is_current(spec_id: str, expected_digest: str) -> tuple[bool, bool]:
            try:
                registered = self.execution_spec_resolver(spec_id)
                if not isinstance(registered, AgentExecutionSpec) or registered.spec_id != spec_id:
                    return False, True
                actual_digest = hashlib.sha256(json.dumps(
                    registered.to_dict(), ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                ).encode("utf-8")).hexdigest()
                # Per-action approvals are not yet represented by this
                # task-level approval record. Do not downgrade that policy.
                if registered.approval_policy == "per_action":
                    return False, True
                return (
                    actual_digest == expected_digest,
                    registered.approval_policy == "required",
                )
            except Exception:
                return False, True

        run = self.store.claim_next_executable(
            worker_id=worker_id.strip(), spec_validator=spec_is_current,
            lease_seconds=lease_seconds,
        )
        return None if run is None else self._record(run)

    def renew_lease(
        self, *, actor_id: str, task_id: str, worker_id: str,
        expected_version: int, lease_seconds: int = 60,
    ) -> TaskRecord:
        """Renew the current worker lease with authorization and compare-and-swap."""
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:lease:renew", task_id):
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
        if not self._allowed(actor, "task:artifact", task_id):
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

    def record_completed_evidence(
        self, *, actor_id: str, task_id: str, expected_version: int,
        reference: str, sha256: str, media_type: str, size_bytes: int,
    ) -> TaskRecord:
        """Attach immutable evidence metadata after the source task succeeded."""
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:evidence:attach", task_id):
            raise PermissionError("completed evidence attachment is not authorized.")
        if not isinstance(reference, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", reference):
            raise ValueError("evidence reference is invalid.")
        if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise ValueError("evidence digest is invalid.")
        if media_type not in {"text/plain", "text/markdown", "application/json"}:
            raise ValueError("evidence media type is unsupported.")
        if type(size_bytes) is not int or not 1 <= size_bytes <= 2 * 1024 * 1024:
            raise ValueError("evidence size is invalid.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        if run.state != "succeeded":
            raise WorkflowTransitionError("evidence can only be attached after task success.")
        self.store.append_task_event(
            task_id, kind="task.evidence.registered", actor_id=actor,
            payload={"reference": reference, "sha256": sha256,
                     "media_type": media_type, "size_bytes": size_bytes},
            expected_version=expected_version,
        )
        return self._record(self.store.get(task_id))

    def record_sandbox_lifecycle(
        self, *, actor_id: str, task_id: str, worker_id: str,
        expected_version: int, kind: str, payload: dict[str, Any],
    ) -> TaskRecord:
        """Journal a gate-first sandbox lifecycle event for the current leased worker."""
        actor = self._actor(actor_id)
        allowed_kinds = {
            "task.sandbox.started", "task.sandbox.completed",
            "task.sandbox.failed", "task.sandbox.cancelled",
        }
        if kind not in allowed_kinds:
            raise ValueError("unsupported sandbox lifecycle event.")
        if not self._allowed(actor, "task:sandbox:event", task_id):
            raise PermissionError("sandbox lifecycle journaling is not authorized.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id must be non-empty bounded text.")
        if not isinstance(payload, dict):
            raise ValueError("sandbox lifecycle payload must be an object.")
        # Keep the journal free of raw command output, workspace paths, and secrets.
        allowed_payload = {"container_id", "exit_code", "duration_seconds",
                           "timed_out", "output_truncated", "cancelled",
                           "stdout_sha256", "stderr_sha256"}
        if set(payload) - allowed_payload:
            raise ValueError("sandbox lifecycle payload contains unsupported fields.")
        container_id = payload.get("container_id")
        if not isinstance(container_id, str) or not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise ValueError("sandbox lifecycle requires a full container ID.")
        for field in ("timed_out", "output_truncated", "cancelled"):
            if field in payload and type(payload[field]) is not bool:
                raise ValueError(f"{field} must be a boolean.")
        if "exit_code" in payload and (type(payload["exit_code"]) is not int or not -1 <= payload["exit_code"] <= 255):
            raise ValueError("exit_code is invalid.")
        if "duration_seconds" in payload and (
            isinstance(payload["duration_seconds"], bool)
            or not isinstance(payload["duration_seconds"], (int, float))
            or not math.isfinite(payload["duration_seconds"])
            or payload["duration_seconds"] < 0
        ):
            raise ValueError("duration_seconds is invalid.")
        for field in ("stdout_sha256", "stderr_sha256"):
            if field in payload and (
                not isinstance(payload[field], str)
                or not re.fullmatch(r"[0-9a-f]{64}", payload[field])
            ):
                raise ValueError(f"{field} must be a lowercase SHA-256 digest.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        if (
            run.state != "running" or run.lease_owner != worker_id.strip()
            or not run.owner_id or not run.agent_execution_spec_id
            or not run.agent_execution_spec_sha256
        ):
            raise WorkflowTransitionError("sandbox events require the current executable task lease.")
        try:
            lease_expiry = datetime.fromisoformat(run.lease_expires_at)
        except (TypeError, ValueError) as exc:
            raise WorkflowConflict("missing or malformed lease cannot journal sandbox events.") from exc
        if lease_expiry.tzinfo is None or lease_expiry.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            raise WorkflowConflict("expired lease cannot journal sandbox events.")
        if kind == "task.sandbox.started" and set(payload) - {"container_id"}:
            raise ValueError("sandbox.started accepts only the container ID.")
        if kind != "task.sandbox.started" and "duration_seconds" not in payload:
            raise ValueError("terminal sandbox events require duration_seconds.")
        if kind == "task.sandbox.completed" and ("exit_code" not in payload or payload.get("exit_code") != 0):
            raise ValueError("sandbox.completed requires a zero exit_code.")
        if kind in {"task.sandbox.failed", "task.sandbox.cancelled"} and "exit_code" not in payload and not payload.get("cancelled", False):
            raise ValueError("failed sandbox events require an exit_code.")
        self.store.append_task_event(
            task_id, kind=kind, actor_id=actor,
            payload=payload, expected_version=expected_version,
        )
        return self._record(self.store.get(task_id))

    def complete(self, *, actor_id: str, task_id: str, expected_version: int,
                 worker_id: str, result: dict[str, Any] | list[Any]) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:complete", task_id):
            raise PermissionError("task completion is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        if not isinstance(worker_id, str) or run.state != "running" or run.lease_owner != worker_id:
            raise WorkflowTransitionError("only the current worker may complete a running task.")
        try:
            lease_expiry = datetime.fromisoformat(run.lease_expires_at)
        except (TypeError, ValueError) as exc:
            raise WorkflowConflict("missing or malformed lease cannot complete task.") from exc
        if lease_expiry.tzinfo is None or lease_expiry.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            raise WorkflowConflict("expired lease cannot complete task.")
        completed = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="succeeded",
            result=result, event_kind="task.completed", actor_id=actor,
            event_payload={"state_version": expected_version + 1},
            expected_lease_owner=worker_id,
        )
        return self._record(completed)

    def fail(self, *, actor_id: str, task_id: str, expected_version: int,
             worker_id: str, error_code: str) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:fail", task_id):
            raise PermissionError("task failure update is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        if run.state != "running" or run.lease_owner != worker_id:
            raise WorkflowTransitionError("only the current worker may fail a running task.")
        try:
            lease_expiry = datetime.fromisoformat(run.lease_expires_at)
        except (TypeError, ValueError) as exc:
            raise WorkflowConflict("missing or malformed lease cannot fail task.") from exc
        if lease_expiry.tzinfo is None or lease_expiry.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            raise WorkflowConflict("expired lease cannot fail task.")
        if not isinstance(error_code, str) or not _CODE.fullmatch(error_code):
            raise ValueError("error_code must be a bounded identifier.")
        failed = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="failed",
            error_code=error_code, event_kind="task.failed", actor_id=actor,
            event_payload={"error_code": error_code, "state_version": expected_version + 1},
            expected_lease_owner=worker_id,
        )
        return self._record(failed)



    def retry_failed(self, *, actor_id: str, task_id: str, expected_version: int) -> TaskRecord:
        """Explicitly enqueue a fresh task from failed/interrupted work; never replay in place.

        The caller must be separately authorized for task:retry. The new run receives
        a distinct idempotency key and fresh approval state, so approval-required work
        must be approved again before a worker can claim it.
        """
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:retry", task_id):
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
        # A stable key makes duplicate submissions for the same observed version idempotent.
        retry_key = f"retry:{original.run_id}:{expected_version}"
        retried = self.store.create(
            idempotency_key=retry_key,
            workflow_name=original.workflow_name,
            definition=original.definition,
        )
        existing_events = self.store.list_task_events(retried.run_id, limit=1)
        if not existing_events:
            self.store.append_task_event(
                retried.run_id, kind="task.created", actor_id=actor,
                payload={"name": retried.workflow_name, "step_count": len(retried.definition),
                         "retry_of": original.run_id, "source_state": original.state,
                         "source_version": original.version,
                         "approval_required": self.store._requires_approval(original.definition)},
                expected_version=retried.version,
            )
        return self._record(self.store.get(retried.run_id))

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
        if not self._allowed(actor, "task:cancel", task_id):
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
