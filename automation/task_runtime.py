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


class LearningReconciliationCancelled(RuntimeError):
    """Cooperative cancellation before a learning event page is committed."""


class TaskRuntime:
    """Task-oriented API with idempotent enqueue and versioned progress events."""

    def __init__(
        self, store: WorkflowRunStore, *,
        authorize: Callable[[str, str, str], bool] | None = None,
        learning_service: Any | None = None,
        learning_owner_resolver: Callable[[WorkflowRun], str] | None = None,
        worker_service_actor_ids: tuple[str, ...] | frozenset[str] = (),
        approval_session_validator: Callable[[str], bool] | None = None,
        approval_execution_authorizer: Callable[[str, str, str, str], bool] | None = None,
    ):
        if not isinstance(store, WorkflowRunStore):
            raise TypeError("store must be a WorkflowRunStore.")
        if authorize is not None and not callable(authorize):
            raise TypeError("authorize must be callable.")
        if learning_service is not None and not callable(
            getattr(learning_service, "record_task_outcome", None)
        ):
            raise TypeError("learning_service must provide record_task_outcome().")
        if (learning_service is None) != (learning_owner_resolver is None):
            raise TypeError("learning service and trusted owner resolver must be supplied together.")
        if learning_owner_resolver is not None and not callable(learning_owner_resolver):
            raise TypeError("learning_owner_resolver must be callable.")
        if approval_session_validator is not None and not callable(approval_session_validator):
            raise TypeError("approval_session_validator must be callable.")
        if approval_execution_authorizer is not None and not callable(approval_execution_authorizer):
            raise TypeError("approval_execution_authorizer must be callable.")
        if isinstance(worker_service_actor_ids, str) or not isinstance(
            worker_service_actor_ids, (tuple, frozenset)
        ):
            raise TypeError("worker_service_actor_ids must be a tuple or frozenset of actor IDs.")
        self.worker_service_actor_ids = frozenset(
            self._actor(actor_id) for actor_id in worker_service_actor_ids
        )
        self.store = store
        self.authorize = authorize
        self.learning_service = learning_service
        self.learning_owner_resolver = learning_owner_resolver
        self.approval_session_validator = approval_session_validator
        self.approval_execution_authorizer = approval_execution_authorizer

    def is_approval_session_hash_live(self, session_hash: str) -> bool:
        """Check a task approval's session digest through a host-owned auth service."""
        if not isinstance(session_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", session_hash):
            return False
        if self.approval_session_validator is None:
            return False
        try:
            return self.approval_session_validator(session_hash) is True
        except Exception:
            return False

    def is_approval_session_live(self, run: WorkflowRun) -> bool:
        """Revalidate the approval at the worker's execution boundary."""
        if not WorkflowRunStore._requires_approval(run.definition):
            return True
        if not run.approved_session_hash:
            return False
        return self.is_approval_session_hash_live(run.approved_session_hash)

    def authorize_approval_execution(self, run: WorkflowRun) -> bool:
        """Obtain the host's atomic approval-execution decision before side effects."""
        if not WorkflowRunStore._requires_approval(run.definition):
            return True
        if (
            not run.approved_session_hash or not run.approved_by
            or not run.owner_id or run.approved_by != run.owner_id
            or not run.approval_digest
            or self.approval_execution_authorizer is None
        ):
            return False
        try:
            return self.approval_execution_authorizer(
                run.approved_session_hash, run.owner_id,
                run.run_id, run.approval_digest,
            ) is True
        except Exception:
            return False

    def cancel_revoked_approval(
        self, *, task_id: str, expected_version: int, worker_id: str,
    ) -> TaskRecord:
        """Cancel a claimed task when its approval session is no longer live."""
        current = self.store.get(task_id)
        if current is None:
            raise KeyError("task not found.")
        if current.state != "running" or current.lease_owner != worker_id:
            raise WorkflowTransitionError("only the current worker may cancel a revoked approval.")
        cancelled = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="cancelled",
            event_kind="task.cancelled", actor_id="system:approval-revocation",
            event_payload={
                "reason": "approval_session_revoked",
                "state_version": expected_version + 1,
                "automatic_replay": False,
            },
            error_code="approval_session_revoked",
            expected_lease_owner=worker_id,
        )
        return self._record(cancelled)

    def _capture_learning_consent(self, run: WorkflowRun) -> tuple[str | None, int | None, bool]:
        """Snapshot the task owner's consent generation before committing an outcome."""
        if self.learning_service is None or self.learning_owner_resolver is None:
            return None, None, False
        try:
            # The host-injected resolver is the authority for learning
            # ownership. Task submitter/worker identity is deliberately separate:
            # service actors may create or complete work on behalf of an owner.
            owner_id = self._actor(self.learning_owner_resolver(run))
            state = self.learning_service.consent_state_for_owner(owner_id)
            if not isinstance(state, dict):
                return owner_id, None, False
            epoch = state.get("consent_epoch")
            if type(epoch) is not int or epoch < 0:
                return owner_id, None, False
            return owner_id, epoch, state.get("local_learning") is True
        except Exception:
            # An unresolved owner or consent state is never eligible for learning.
            return None, None, False

    def _record_learning_outcome(
        self, run: WorkflowRun, outcome: str, committed_version: int, *,
        owner_id: str | None, consent_epoch: int | None, learning_eligible: bool,
    ) -> None:
        """Best-effort post-commit learning fenced to the consent generation at commit."""
        if (
            self.learning_service is None or not learning_eligible
            or owner_id is None or consent_epoch is None
        ):
            return
        try:
            self.learning_service.record_task_outcome(
                owner_id, outcome,
                source_event_id=f"task:{run.run_id}:{outcome}:{committed_version}",
                expected_consent_epoch=consent_epoch,
            )
        except Exception:
            # Learning is an optional post-commit side effect and fails closed.
            return

    @staticmethod
    def _scoped_idempotency_key(actor: str, key: str) -> str:
        """Namespace caller retry keys by authenticated task owner."""
        if (not isinstance(key, str) or not key.strip() or len(key) > 200
                or "\x00" in key):
            raise ValueError("idempotency_key must be non-empty bounded text.")
        return hashlib.sha256((actor + "\x00" + key.strip()).encode("utf-8")).hexdigest()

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

    def _owned_run(self, actor: str, task_id: str) -> WorkflowRun:
        run = self.store.get(task_id, owner_id=actor)
        if run is None:
            raise KeyError("task not found.")
        return run

    def _owned_or_worker_run(self, actor: str, task_id: str) -> WorkflowRun:
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        if run.owner_id != actor and actor not in self.worker_service_actor_ids:
            raise KeyError("task not found.")
        return run

    @staticmethod
    def _record(run: WorkflowRun) -> TaskRecord:
        return TaskRecord(run.run_id, run.workflow_name, run.state, run.definition, run.result,
                          run.error_code, run.version, run.attempts, run.created_at, run.updated_at,
                          run.lease_owner, run.lease_expires_at)

    def enqueue(self, *, actor_id: str, idempotency_key: str, name: str, steps: list[dict[str, Any]]) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:create", ""):
            raise PermissionError("task creation is not authorized.")
        scoped_key = self._scoped_idempotency_key(actor, idempotency_key)
        run = self.store.create(
            idempotency_key=scoped_key, workflow_name=name,
            definition=steps, owner_id=actor,
            initial_event={
                "kind": "task.created",
                "actor_id": actor,
                "payload": {"name": name, "step_count": len(steps)},
            },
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
        if not self._allowed(actor, "task:list", ""):
            raise PermissionError("task listing is not authorized.")
        return [self._record(run) for run in self.store.list_runs(
            state=state, limit=limit, owner_id=actor,
        )]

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
        runs = self.store.list_runs(state=state, limit=limit, owner_id=actor)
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
        run = self._owned_run(actor, task_id)
        return self._record(run)

    def approve(self, *, actor_id: str, task_id: str, session_id: str, expected_version: int) -> TaskRecord:
        """Approve the exact queued workflow version for the authenticated session."""
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:approve", task_id):
            raise PermissionError("task approval is not authorized.")
        run = self._owned_run(actor, task_id)
        if not any(step.get("requires_approval", True) is True for step in run.definition):
            raise WorkflowTransitionError("task does not require approval.")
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
        return self.revoke_session_approvals_by_hash(session_hash)

    def revoke_session_approvals_by_hash(self, session_hash: str) -> list[TaskRecord]:
        """Cancel queued approvals identified by a SHA-256 session token digest."""
        if not isinstance(session_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", session_hash):
            raise ValueError("session_hash must be a lowercase SHA-256 digest.")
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
                if run.owner_id is None or run.approved_by != run.owner_id:
                    continue
                try:
                    # This is a host-internal security lifecycle operation, not
                    # a user cancellation request. It must still work after the
                    # account is disabled and its permissions are withdrawn.
                    cancelled = self.store.transition_with_event(
                        run.run_id, expected_version=run.version,
                        to_state="cancelled", error_code="session_revoked",
                        event_kind="task.cancelled", actor_id="system:session-revocation",
                        event_payload={
                            "state_version": run.version + 1,
                            "reason": "session_revoked",
                            "approved_by": run.approved_by,
                        },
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
        self._owned_or_worker_run(actor, task_id)
        return self.store.list_task_events(
            task_id, after_sequence=after_sequence, limit=limit,
        )


    def recent_events(
        self, *, actor_id: str, task_id: str, limit: int = 100,
    ) -> list[TaskEvent]:
        """Read the newest bounded events for one owner-authorized task.

        The returned page is ordered oldest-to-newest so consumers can process
        event sequence numbers deterministically. Payloads remain available only
        to callers holding the existing task:read capability.
        """
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:read", task_id):
            raise PermissionError("task event read is not authorized.")
        self._owned_run(actor, task_id)
        return self.store.list_recent_task_events(task_id, limit=limit)


    def record_progress(self, *, actor_id: str, task_id: str, expected_version: int,
                        message: str, percent: int | None = None) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:progress", task_id):
            raise PermissionError("task progress update is not authorized.")
        if not isinstance(message, str) or not message.strip() or len(message) > 1000 or "\x00" in message:
            raise ValueError("message must be non-empty bounded text.")
        if percent is not None and (type(percent) is not int or not 0 <= percent <= 100):
            raise ValueError("percent must be an integer from 0 to 100.")
        run = self._owned_run(actor, task_id)
        if run.state != "running":
            raise WorkflowTransitionError("progress can only be recorded for a running task.")
        self.store.append_task_event(task_id, kind="task.progress", actor_id=actor,
                                     payload={"message": message.strip(), "percent": percent},
                                     expected_version=expected_version)
        return self._record(self.store.get(task_id, owner_id=actor))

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
        self._owned_or_worker_run(actor, task_id)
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
        run = self._owned_run(actor, task_id)
        if run.state != "running":
            raise WorkflowTransitionError("artifacts can only be attached to a running task.")
        self.store.append_task_event(task_id, kind="task.artifact", actor_id=actor,
                                     payload={"artifact_type": artifact_type, "reference": reference.strip(),
                                              "metadata": metadata},
                                     expected_version=expected_version)
        return self._record(self.store.get(task_id, owner_id=actor))

    def complete(self, *, actor_id: str, task_id: str, expected_version: int,
                 worker_id: str, result: dict[str, Any] | list[Any]) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:complete", task_id):
            raise PermissionError("task completion is not authorized.")
        run = self._owned_or_worker_run(actor, task_id)
        if not isinstance(worker_id, str) or run.state != "running" or run.lease_owner != worker_id:
            raise WorkflowTransitionError("only the current worker may complete a running task.")
        if not run.lease_expires_at or datetime.fromisoformat(run.lease_expires_at) < datetime.now(timezone.utc):
            raise WorkflowConflict("expired lease cannot complete task.")
        owner_id, consent_epoch, learning_eligible = self._capture_learning_consent(run)
        completed = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="succeeded",
            result=result, event_kind="task.completed", actor_id=actor,
            event_payload={
                "state_version": expected_version + 1,
                "learning_consent_epoch": consent_epoch,
                "learning_owner_digest": (
                    self.store._learning_owner_digest(owner_id) if owner_id is not None else None
                ),
                "learning_eligible": learning_eligible,
            },
            expected_lease_owner=worker_id.strip(),
        )
        self._record_learning_outcome(
            run, "success", completed.version, owner_id=owner_id,
            consent_epoch=consent_epoch, learning_eligible=learning_eligible,
        )
        return self._record(completed)

    def fail(self, *, actor_id: str, task_id: str, expected_version: int,
             worker_id: str, error_code: str) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:fail", task_id):
            raise PermissionError("task failure update is not authorized.")
        run = self._owned_or_worker_run(actor, task_id)
        if run.state != "running" or run.lease_owner != worker_id:
            raise WorkflowTransitionError("only the current worker may fail a running task.")
        if not isinstance(error_code, str) or not _CODE.fullmatch(error_code):
            raise ValueError("error_code must be a bounded identifier.")
        owner_id, consent_epoch, learning_eligible = self._capture_learning_consent(run)
        failed = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="failed",
            error_code=error_code, event_kind="task.failed", actor_id=actor,
            event_payload={
                "error_code": error_code,
                "state_version": expected_version + 1,
                "learning_consent_epoch": consent_epoch,
                "learning_owner_digest": (
                    self.store._learning_owner_digest(owner_id) if owner_id is not None else None
                ),
                "learning_eligible": learning_eligible,
            },
            expected_lease_owner=worker_id.strip(),
        )
        self._record_learning_outcome(
            run, "failure", failed.version, owner_id=owner_id,
            consent_epoch=consent_epoch, learning_eligible=learning_eligible,
        )
        return self._record(failed)


    def reconcile_learning_events(
        self, *, actor_id: str, limit: int = 100,
        should_continue: Callable[[], bool] | None = None,
    ) -> dict[str, int]:
        """Replay committed terminal events into consented owner learning.

        This is a host-maintenance capability, not a user-facing task action.
        The authenticated actor must hold task:learning:reconcile, and the
        configured resolver must map persisted task metadata to its true owner.
        Events are idempotent in the learning ledger; a per-owner SQLite cursor
        advances only after the whole page succeeds.
        """
        actor = self._actor(actor_id)
        if self.learning_service is None or self.learning_owner_resolver is None:
            raise RuntimeError("learning_reconciliation_not_configured")
        if not self._allowed(actor, "task:learning:reconcile", ""):
            raise PermissionError("learning reconciliation is not authorized.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if should_continue is not None and not callable(should_continue):
            raise TypeError("should_continue_must_be_callable")

        def check_continuation() -> None:
            if should_continue is None:
                return
            try:
                allowed = should_continue()
            except Exception:
                raise LearningReconciliationCancelled(
                    "learning_reconciliation_cancelled",
                ) from None
            if allowed is not True:
                raise LearningReconciliationCancelled(
                    "learning_reconciliation_cancelled",
                )

        check_continuation()
        cursor = self.store.get_learning_reconciliation_cursor(actor)
        events = self.store.list_task_events_after_event_id(
            after_event_id=cursor, limit=limit,
        )
        recorded = skipped = 0
        last_event_id = cursor
        for event in events:
            check_continuation()
            last_event_id = event.event_id
            # Only committed terminal outcomes are eligible learning signals.
            # Filter ordinary task/progress/artifact events before database or
            # identity-provider work; this keeps unrelated events cheap and
            # prevents an unrelated owner's resolver outage from blocking us.
            if event.kind not in {"task.completed", "task.failed"}:
                skipped += 1
                continue
            state_version = event.payload.get("state_version")
            consent_epoch = event.payload.get("learning_consent_epoch")
            owner_digest = event.payload.get("learning_owner_digest")
            if (
                type(state_version) is not int or state_version < 1
                or event.payload.get("learning_eligible") is not True
                or type(consent_epoch) is not int or consent_epoch < 0
                or not isinstance(owner_digest, str)
                or owner_digest != self.store._learning_owner_digest(actor)
            ):
                # The event carries a deterministic owner pseudonym. A mismatch
                # is enough to skip it; the trusted resolver is still required
                # for matching candidates before any learning write occurs.
                skipped += 1
                continue
            run = self.store.get(event.task_id)
            if run is None:
                skipped += 1
                continue
            # Never infer ownership from the submitting or worker actor. Verify
            # a digest-matching candidate against the host-injected resolver.
            try:
                resolved_owner = self._actor(self.learning_owner_resolver(run))
            except Exception:
                raise RuntimeError("learning_owner_resolution_failed") from None
            if resolved_owner != actor:
                skipped += 1
                continue
            try:
                consent_state = self.learning_service.consent_state_for_owner(actor)
            except Exception:
                raise RuntimeError("learning_consent_state_unavailable") from None
            if (
                not isinstance(consent_state, dict)
                or consent_state.get("local_learning") is not True
                or consent_state.get("consent_epoch") != consent_epoch
            ):
                # Do not backfill signals created while consent was disabled or
                # under a prior consent generation.
                skipped += 1
                continue
            outcome = "success" if event.kind == "task.completed" else "failure"
            source_event_id = f"task:{run.run_id}:{outcome}:{state_version}"
            check_continuation()
            try:
                accepted = self.learning_service.record_task_outcome(
                    actor, outcome, source_event_id=source_event_id,
                    expected_consent_epoch=consent_epoch,
                )
            except Exception:
                # Leave the cursor untouched; a retry safely replays this page.
                raise RuntimeError("learning_event_recording_failed") from None
            if accepted is True:
                recorded += 1
            else:
                # Consent may have been revoked. The immutable task event stays
                # intact, but this event must not be promoted into learning.
                skipped += 1

        check_continuation()
        if events:
            self.store.advance_learning_reconciliation_cursor(
                actor, expected_event_id=cursor, next_event_id=last_event_id,
            )
        return {
            "scanned": len(events),
            "recorded": recorded,
            "skipped": skipped,
            "last_event_id": last_event_id,
        }



    def reconcile_learning_events_with_guard(
        self, *, actor_id: str, limit: int = 100,
        should_continue: Callable[[], bool],
    ) -> dict[str, int]:
        """Reconcile with cancellation checks inside the durable event page."""
        return self.reconcile_learning_events(
            actor_id=actor_id, limit=limit, should_continue=should_continue,
        )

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
        original = self._owned_run(actor, task_id)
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
            owner_id=actor,
            initial_event={
                "kind": "task.created",
                "actor_id": actor,
                "payload": {
                    "name": original.workflow_name,
                    "step_count": len(original.definition),
                    "retry_of": original.run_id,
                    "source_state": original.state,
                    "source_version": original.version,
                    "approval_required": self.store._requires_approval(original.definition),
                },
            },
        )
        return self._record(retried)

    def recover_expired(
        self, *, actor_id: str, limit: int = 50,
        owner_id: str | None = None,
    ) -> list[TaskRecord]:
        """Mark expired leases interrupted, optionally scoped to one task owner."""
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:recover", ""):
            raise PermissionError("task recovery is not authorized.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if owner_id is not None:
            owner_id = self._actor(owner_id)
        interrupted = self.store.recover_expired_with_events(
            actor_id=actor, limit=limit, owner_id=owner_id,
        )
        return [self._record(run) for run in interrupted]

    def cancel(self, *, actor_id: str, task_id: str, expected_version: int) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:cancel", task_id):
            raise PermissionError("task cancellation is not authorized.")
        run = self._owned_run(actor, task_id)
        cancelled = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="cancelled",
            error_code="cancelled", event_kind="task.cancelled", actor_id=actor,
            event_payload={"state_version": expected_version + 1},
        )
        return self._record(cancelled)
