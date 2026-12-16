"""Unified task facade over Yuki's durable workflow journal.

This service records task state and progress; it does not execute arbitrary
code or automatically replay work after an expired worker lease.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import re
import time
from typing import Any, Callable

from automation.workflow_store import WorkflowConflict, WorkflowRun, WorkflowRunStore, WorkflowTransitionError
from automation.execution_evidence_stager import ExecutionEvidenceStager, StagedExecutionEvidence
from core.workload_identity import WorkloadCredentialClaims, WorkloadCredentialVerifier
from core.delegation_authority import DelegationAuthority
from core.authorization import AuthorizationRequest, Principal
from core.authorization_gateway import AuthorizationGateway

_EVENT_KINDS = frozenset({"task.created", "task.approved", "task.progress", "task.artifact", "task.completed", "task.failed", "task.cancelled", "task.interrupted"})
_CODE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_LEARNING_TASK_TYPES = frozenset({"coding", "research", "writing", "planning", "file_management", "question_answering", "workflow", "other"})
_LEARNING_STRATEGY = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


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
    approval_id: str | None = None
    lease_generation: str | None = None


class TaskRuntime:
    """Task-oriented API with idempotent enqueue and versioned progress events."""

    def __init__(
        self, store: WorkflowRunStore, *,
        authorize: Callable[[str, str, str], bool] | None = None,
        learning_service: Any | None = None,
        workload_credential_verifier: WorkloadCredentialVerifier | None = None,
        workload_audience: str | None = None,
        delegation_authority: DelegationAuthority | None = None,
        require_workload_delegation: bool = False,
        credential_clock: Callable[[], float] = time.time,
        authorization_gateway: AuthorizationGateway | None = None,
        principal_for_actor: Callable[[str], Principal] | None = None,
        policy_revision: str | None = None,
        learning_reconciliation_authorize: Callable[[str], bool] | None = None,
    ):
        if not isinstance(store, WorkflowRunStore):
            raise TypeError("store must be a WorkflowRunStore.")
        if authorize is not None and not callable(authorize):
            raise TypeError("authorize must be callable.")
        if learning_reconciliation_authorize is not None and not callable(learning_reconciliation_authorize):
            raise TypeError("learning_reconciliation_authorize must be callable.")
        if authorization_gateway is not None and not isinstance(authorization_gateway, AuthorizationGateway):
            raise TypeError("authorization_gateway must be an AuthorizationGateway.")
        if (authorization_gateway is None) != (principal_for_actor is None):
            raise ValueError("authorization gateway and trusted principal resolver must be configured together.")
        if principal_for_actor is not None and not callable(principal_for_actor):
            raise TypeError("principal_for_actor must be callable.")
        if authorization_gateway is not None and authorize is not None:
            raise ValueError("configure either central authorization or the legacy authorize callback, not both.")
        if authorization_gateway is not None and (
            not isinstance(policy_revision, str) or not policy_revision.strip()
        ):
            raise ValueError("central task authorization requires an exact policy revision.")
        if policy_revision is not None and (
            not isinstance(policy_revision, str) or not policy_revision.strip() or len(policy_revision) > 128
        ):
            raise ValueError("policy_revision must be bounded non-empty text.")
        if (learning_service is not None
                and not callable(getattr(learning_service, "record_task_outcome", None))):
            raise TypeError("learning_service must provide record_task_outcome().")
        if workload_credential_verifier is not None and not callable(getattr(workload_credential_verifier, "verify", None)):
            raise TypeError("workload_credential_verifier must implement verify().")
        if delegation_authority is not None and not isinstance(delegation_authority, DelegationAuthority):
            raise TypeError("delegation_authority must be a DelegationAuthority.")
        if type(require_workload_delegation) is not bool:
            raise TypeError("require_workload_delegation must be a boolean.")
        if require_workload_delegation and (
            workload_credential_verifier is None or delegation_authority is None
        ):
            raise ValueError("required workload delegation needs a verifier and delegation authority.")
        if delegation_authority is not None and (
            Path(store.database_path).expanduser().resolve()
            != Path(delegation_authority.database_path).expanduser().resolve()
        ):
            raise ValueError("atomic delegation enforcement requires the delegation authority and workflow store to share one SQLite database.")
        if workload_credential_verifier is not None and (
            not isinstance(workload_audience, str) or not workload_audience.strip()
            or len(workload_audience) > 256
        ):
            raise ValueError("workload_audience is required with a credential verifier.")
        if workload_credential_verifier is None and workload_audience is not None:
            raise ValueError("workload_audience requires a credential verifier.")
        if not callable(credential_clock):
            raise TypeError("credential_clock must be callable.")
        self.store = store
        self.authorize = authorize
        # Separate trusted host-maintenance authority; never inferred from an
        # end-user task permission or a caller-supplied actor string.
        self.learning_reconciliation_authorize = learning_reconciliation_authorize
        self.authorization_gateway = authorization_gateway
        self.principal_for_actor = principal_for_actor
        self.policy_revision = policy_revision
        self.learning_service = learning_service
        self.workload_credential_verifier = workload_credential_verifier
        self.workload_audience = workload_audience.strip() if workload_audience else None
        self.delegation_authority = delegation_authority
        self.require_workload_delegation = require_workload_delegation
        self.credential_clock = credential_clock
        self._execution_evidence_stager: ExecutionEvidenceStager | None = None

    def _evidence_task_state(self, owner_id: str, task_id: str) -> str:
        """Resolve task state from the owner-scoped durable workflow journal."""
        run = self.store.get_for_owner(task_id, owner_id=owner_id)
        return run.state if run is not None else "unavailable"

    def _evidence_stager(self) -> ExecutionEvidenceStager:
        """Lazily compose evidence staging with this runtime's trusted policy."""
        if self.authorize is None and self.authorization_gateway is None:
            raise PermissionError("execution evidence staging is unavailable without task authorization.")
        if self._execution_evidence_stager is None:
            self._execution_evidence_stager = ExecutionEvidenceStager(
                self.store,
                authorize=self._allowed,
                task_state=self._evidence_task_state,
            )
        return self._execution_evidence_stager

    def stage_execution_evidence(
        self, *, actor_id: str, task_id: str, content: bytes,
    ) -> StagedExecutionEvidence:
        """Stage bounded output for an owner's running task; never marks it trusted."""
        actor = self._actor(actor_id)
        return self._evidence_stager().stage(
            owner_id=actor, task_id=task_id, content=content,
        )

    def list_recoverable_execution_evidence(
        self, *, actor_id: str, limit: int = 50, scan_limit: int = 1000,
    ) -> tuple[str, ...]:
        """List succeeded tasks with staged output under a dedicated permission."""
        actor = self._actor(actor_id)
        return self._evidence_stager().list_recoverable_tasks(
            actor_id=actor, limit=limit, scan_limit=scan_limit,
        )

    def get_execution_evidence(
        self, *, actor_id: str, task_id: str,
    ) -> StagedExecutionEvidence:
        """Read staged bytes only after the same owner's task has succeeded."""
        actor = self._actor(actor_id)
        return self._evidence_stager().get_for_succeeded_task(
            actor_id=actor, task_id=task_id,
        )

    def _record_experience(
        self, actor: str, outcome: str, *, task_type: str | None = None,
        strategy_id: str | None = None, source_event_id: str | None = None,
    ) -> None:
        """Record bounded, content-free signals after the durable transition commits."""
        if self.learning_service is None:
            return
        try:
            if task_type is not None and strategy_id is not None:
                self.learning_service.record_strategy_outcome(
                    actor, task_type=task_type, strategy_id=strategy_id, outcome=outcome,
                    source_event_id=source_event_id,
                )
            else:
                self.learning_service.record_task_outcome(
                    actor, outcome, source_event_id=source_event_id,
                )
        except Exception:
            # Learning is an optional side effect; it must never reverse or
            # misreport an already committed task state transition.
            return

    def _learning_context(self, run: WorkflowRun) -> tuple[str | None, str | None]:
        """Read only the trusted strategy labels persisted at task creation."""
        if self.learning_service is None:
            return None, None
        try:
            events = self.store.list_task_events(run.run_id, limit=1)
            if not events or events[0].kind != "task.created":
                return None, None
            payload = events[0].payload
            task_type = payload.get("learning_task_type")
            strategy_id = payload.get("learning_strategy_id")
            if (isinstance(task_type, str) and task_type in _LEARNING_TASK_TYPES
                    and isinstance(strategy_id, str) and _LEARNING_STRATEGY.fullmatch(strategy_id)):
                return task_type, strategy_id
        except Exception:
            pass
        return None, None

    @staticmethod
    def _actor(actor_id: str) -> str:
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        return actor_id.strip()

    def _allowed(self, actor: str, action: str, task_id: str) -> bool:
        if self.authorization_gateway is not None:
            try:
                principal = self.principal_for_actor(actor)
                if not isinstance(principal, Principal) or principal.principal_id != actor:
                    return False
                request = AuthorizationRequest(
                    principal=principal,
                    action=action,
                    resource=("task:" + task_id) if task_id else "task:collection",
                    task_id=task_id or None,
                    expected_policy_revision=self.policy_revision,
                )
                return self.authorization_gateway.authorize(request).allowed is True
            except Exception:
                return False
        if self.authorize is None:
            return False
        try:
            return self.authorize(actor, action, task_id) is True
        except Exception:
            return False

    def _verify_worker_credential(
        self, run: WorkflowRun, worker_id: str,
        credential: str | None, action: str,
    ) -> tuple[str, Callable[[Any], None] | None]:
        """Verify one-use workload proof and bind delegation to the task write.

        The returned fence is repeated inside the workflow database transaction.
        When delegation is required, revocation and task mutation serialize on
        the same SQLite write lock.
        """
        if self.workload_credential_verifier is None:
            if credential is not None:
                raise PermissionError("workload credential verifier is not configured.")
            if not run.lease_generation:
                raise PermissionError("task lease generation is unavailable.")
            return run.lease_generation, None
        if not isinstance(credential, str) or not credential:
            raise PermissionError("workload credential is required.")
        if not run.lease_generation:
            raise PermissionError("task lease generation is unavailable.")
        try:
            now = self.credential_clock()
            if type(now) not in (int, float) or now < 0:
                raise ValueError("invalid credential clock")
            now_epoch = int(now)
            claims = self.workload_credential_verifier.verify(
                credential,
                expected_audience=self.workload_audience,
                expected_task_id=run.run_id,
                expected_lease_generation=run.lease_generation,
                now=now_epoch,
            )
        except Exception as exc:
            raise PermissionError("workload credential rejected.") from exc
        if not isinstance(claims, WorkloadCredentialClaims):
            raise PermissionError("workload credential verifier returned invalid claims.")
        if (
            claims.subject != worker_id
            or claims.task_id != run.run_id
            or claims.lease_generation != run.lease_generation
            or claims.audience != self.workload_audience
            or action not in claims.scopes
        ):
            raise PermissionError("workload credential is not authorized for this task action.")

        if self.authorization_gateway is not None:
            workload_principal = Principal(
                claims.subject, "workload",
                tenant_id=claims.tenant_id,
                agent_id=claims.agent_id,
                permissions=claims.scopes,
            )
            workload_request = AuthorizationRequest(
                principal=workload_principal,
                action=action,
                resource="task:" + run.run_id,
                risk="high",
                task_id=run.run_id,
                delegation_id=claims.delegation_id,
                approval_id=run.approval_id,
                expected_policy_revision=self.policy_revision,
            )
            decision = self.authorization_gateway.authorize(workload_request)
            if decision.allowed is not True:
                raise PermissionError("workload principal is not authorized.")

        delegation_fence = None
        if self.require_workload_delegation or claims.delegation_id is not None:
            if not claims.delegation_id:
                raise PermissionError("workload delegation is required.")
            if self.delegation_authority is None:
                raise PermissionError("delegation authority is unavailable.")
            delegation_context = {
                "grantee_id": claims.subject,
                "tenant_id": claims.tenant_id,
                "agent_id": claims.agent_id,
                "task_id": run.run_id,
                "lease_generation": run.lease_generation,
                "scopes": frozenset({action}),
                "now": now_epoch,
            }
            try:
                # Preflight provides a clear rejection. The authoritative check
                # is repeated inside the protected mutation transaction below.
                self.delegation_authority.verify(claims.delegation_id, **delegation_context)
            except Exception as exc:
                raise PermissionError("delegation is invalid or revoked.") from exc

            def delegation_fence(db) -> None:
                self.delegation_authority.verify_in_transaction(
                    db, claims.delegation_id, **delegation_context,
                )

        return run.lease_generation, delegation_fence

    def submit_feedback(
        self, *, actor_id: str, task_id: str, rating: int,
        corrected: bool = False,
    ) -> dict[str, Any]:
        """Accept one explicit, content-free owner rating for a terminal task."""
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:feedback", task_id):
            raise PermissionError("task feedback is not authorized.")
        run = self.store.get_for_owner(task_id, owner_id=actor)
        if run is None:
            raise KeyError("task not found.")
        event = self.store.append_task_feedback(
            task_id, owner_id=actor, actor_id=actor, rating=rating,
            corrected=corrected, expected_version=run.version,
        )
        task_type, strategy_id = self._learning_context(run)
        task_type = task_type or "workflow"
        outcome = "user_corrected" if corrected else (
            "success" if rating >= 4 else "partial" if rating == 3 else "failure"
        )
        recorded = False
        if self.learning_service is not None:
            try:
                recorded = self.learning_service.record_user_feedback(
                    actor, task_type=task_type, outcome=outcome, rating=rating,
                    source_event_id=f"{task_id}:feedback:{event.sequence}",
                ) is True
            except Exception:
                # The immutable task event remains the source of truth. A
                # separate reconciler can replay it if the learning ledger is
                # unavailable; never make feedback submission unsafe to retry.
                recorded = False
        return {
            "task_id": task_id, "rating": rating, "corrected": corrected,
            "learning_recorded": recorded, "event_sequence": event.sequence,
            "strategy_id": strategy_id,
        }

    def reconcile_learning_events(
        self, *, actor_id: str, limit: int = 100,
    ) -> dict[str, int]:
        """Replay bounded owner-scoped terminal events into the opt-in learning ledger.

        This never executes a task. The caller supplies the authenticated owner;
        the store query independently enforces that owner's task boundary.
        Advance the durable cursor only after every event in this page is handled.
        """
        actor = self._actor(actor_id)
        # Reconciliation is a host maintenance operation, not an interactive
        # user action. A trusted composition must explicitly authorize this
        # owner; normal task permissions cannot grant this capability.
        try:
            maintenance_allowed = (
                self.learning_reconciliation_authorize is not None
                and self.learning_reconciliation_authorize(actor) is True
            )
        except Exception:
            maintenance_allowed = False
        if not maintenance_allowed:
            raise PermissionError("learning reconciliation is not authorized.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if self.learning_service is None:
            return {"scanned": 0, "recorded": 0, "skipped": 0,
                    "last_event_id": self.store.get_learning_reconciliation_cursor(actor)}
        cursor = self.store.get_learning_reconciliation_cursor(actor)
        events = self.store.list_owner_task_events(
            actor, after_event_id=cursor, limit=limit,
        )
        recorded = skipped = 0
        last_event_id = cursor
        for event in events:
            last_event_id = event.event_id
            if event.kind not in {"task.completed", "task.failed", "task.feedback"}:
                skipped += 1
                continue
            run = self.store.get_for_owner(event.task_id, owner_id=actor)
            if run is None:
                skipped += 1
                continue
            task_type, strategy_id = self._learning_context(run)
            task_type = task_type or "workflow"
            try:
                if event.kind == "task.completed":
                    outcome = "success"
                    version = event.payload.get("state_version")
                    if type(version) is not int or version < 1:
                        skipped += 1
                        continue
                    source_id = f"{event.task_id}:completed:{version}"
                    if strategy_id is not None:
                        ok = self.learning_service.record_strategy_outcome(
                            actor, task_type=task_type, strategy_id=strategy_id,
                            outcome=outcome, source_event_id=source_id,
                        )
                    else:
                        ok = self.learning_service.record_task_outcome(
                            actor, outcome, source_event_id=source_id,
                        )
                elif event.kind == "task.failed":
                    outcome = "failure"
                    version = event.payload.get("state_version")
                    if type(version) is not int or version < 1:
                        skipped += 1
                        continue
                    source_id = f"{event.task_id}:failed:{version}"
                    if strategy_id is not None:
                        ok = self.learning_service.record_strategy_outcome(
                            actor, task_type=task_type, strategy_id=strategy_id,
                            outcome=outcome, source_event_id=source_id,
                        )
                    else:
                        ok = self.learning_service.record_task_outcome(
                            actor, outcome, source_event_id=source_id,
                        )
                else:
                    rating = event.payload.get("rating")
                    corrected = event.payload.get("corrected")
                    if type(rating) is not int or not 1 <= rating <= 5 or type(corrected) is not bool:
                        skipped += 1
                        continue
                    outcome = "user_corrected" if corrected else (
                        "success" if rating >= 4 else "partial" if rating == 3 else "failure"
                    )
                    ok = self.learning_service.record_user_feedback(
                        actor, task_type=task_type, outcome=outcome, rating=rating,
                        source_event_id=f"{event.task_id}:feedback:{event.sequence}",
                    )
                if ok is True:
                    recorded += 1
                else:
                    skipped += 1
            except Exception:
                # Do not advance the durable cursor past an event that failed;
                # retrying this page is idempotent.
                raise
        if events:
            self.store.advance_learning_reconciliation_cursor(
                actor, expected_event_id=cursor, next_event_id=last_event_id,
            )
        return {
            "scanned": len(events), "recorded": recorded, "skipped": skipped,
            "last_event_id": last_event_id,
        }

    def active_lease(self, task_id: str):
        """Return a bounded active lease snapshot for the trusted credential issuer."""
        from core.workload_credential_issuer import ActiveTaskLease
        run = self.store.get(task_id)
        if (
            run is None or run.state != "running"
            or not run.lease_owner or not run.lease_generation
        ):
            return None
        try:
            expiry = datetime.fromisoformat(run.lease_expires_at or "")
        except (TypeError, ValueError):
            return None
        if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
            return None
        return ActiveTaskLease(
            run.run_id, run.lease_owner, run.lease_generation, int(expiry.timestamp())
        )

    @staticmethod
    def _record(run: WorkflowRun) -> TaskRecord:
        return TaskRecord(run.run_id, run.workflow_name, run.state, run.definition, run.result,
                          run.error_code, run.version, run.attempts, run.created_at, run.updated_at,
                          run.lease_owner, run.lease_expires_at, run.approval_id, run.lease_generation)

    def is_authorized(self, *, actor_id: str, action: str, resource_id: str = "") -> bool:
        """Expose a fail-closed permission check for host-controlled runtime actions."""
        actor = self._actor(actor_id)
        if not isinstance(action, str) or not action:
            return False
        return self._allowed(actor, action, resource_id)

    @staticmethod
    def _owner_scoped_key(owner_hash: str, idempotency_key: str) -> str:
        """Namespace caller idempotency keys without storing raw keys across owners."""
        digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        return f"{owner_hash}:{digest}"

    def enqueue(
        self, *, actor_id: str, idempotency_key: str, name: str,
        steps: list[dict[str, Any]], learning_task_type: str | None = None,
        learning_strategy_id: str | None = None,
    ) -> TaskRecord:
        actor = self._actor(actor_id)
        if (learning_task_type is None) != (learning_strategy_id is None):
            raise ValueError("learning_task_type_and_strategy_id_must_be_provided_together")
        if learning_task_type is not None and (
            not isinstance(learning_task_type, str)
            or learning_task_type not in _LEARNING_TASK_TYPES
            or not isinstance(learning_strategy_id, str)
            or not _LEARNING_STRATEGY.fullmatch(learning_strategy_id)
        ):
            raise ValueError("learning_strategy_metadata_invalid")
        if not self._allowed(actor, "task:create", ""):
            raise PermissionError("task creation is not authorized.")
        run = self.store.create(
            idempotency_key=self._owner_scoped_key(
                self.store.owner_digest(actor), idempotency_key,
            ),
            workflow_name=name,
            definition=steps, owner_hash=self.store.owner_digest(actor),
        )
        existing = self.store.list_task_events(run.run_id, limit=1)
        if not existing:
            payload = {"name": run.workflow_name, "step_count": len(run.definition)}
            if learning_task_type is not None:
                payload.update({"learning_task_type": learning_task_type,
                                "learning_strategy_id": learning_strategy_id})
            self.store.append_task_event(run.run_id, kind="task.created", actor_id=actor,
                                         payload=payload, expected_version=run.version)
        elif learning_task_type is not None:
            prior = existing[0].payload
            if (prior.get("learning_task_type"), prior.get("learning_strategy_id")) != (
                learning_task_type, learning_strategy_id
            ):
                raise WorkflowConflict("idempotent_task_learning_metadata_conflict")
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
        return [self._record(run) for run in self.store.list_for_owner(
            owner_id=actor, state=state, limit=limit,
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
        runs = self.store.list_for_owner(owner_id=actor, state=state, limit=limit)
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
        run = self.store.get_for_owner(task_id, owner_id=actor)
        if run is None:
            raise KeyError("task not found.")
        return self._record(run)

    def approve(self, *, actor_id: str, task_id: str, session_id: str, expected_version: int) -> TaskRecord:
        """Approve the exact queued workflow version for the authenticated session."""
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:approve", task_id):
            raise PermissionError("task approval is not authorized.")
        run = self.store.get_for_owner(task_id, owner_id=actor)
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
        if self.store.get_for_owner(task_id, owner_id=actor) is None:
            raise KeyError("task not found.")
        return self.store.list_task_events(
            task_id, after_sequence=after_sequence, limit=limit,
        )

    def record_progress(self, *, actor_id: str, task_id: str, expected_version: int, expected_lease_generation: str | None = None,
                        worker_id: str, message: str, percent: int | None = None,
                        workload_credential: str | None = None) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:progress", task_id):
            raise PermissionError("task progress update is not authorized.")
        if not isinstance(message, str) or not message.strip() or len(message) > 1000 or "\x00" in message:
            raise ValueError("message must be non-empty bounded text.")
        if percent is not None and (type(percent) is not int or not 0 <= percent <= 100):
            raise ValueError("percent must be an integer from 0 to 100.")
        run = self.store.get_for_owner(task_id, owner_id=actor)
        if run is None:
            raise KeyError("task not found.")
        if run.state != "running":
            raise WorkflowTransitionError("progress can only be recorded for a running task.")
        if not expected_lease_generation or run.lease_generation != expected_lease_generation:
            raise WorkflowConflict("worker lease generation changed; reload the claimed lease.")
        lease_generation, delegation_fence = self._verify_worker_credential(
            run, worker_id, workload_credential, "task:progress"
        )
        self.store.append_task_event(task_id, kind="task.progress", actor_id=actor,
                                     payload={"message": message.strip(), "percent": percent},
                                     expected_version=expected_version,
                                     expected_lease_owner=worker_id,
                                     expected_lease_generation=expected_lease_generation,
                                     delegation_fence=delegation_fence)
        return self._record(self.store.get_for_owner(task_id, owner_id=actor))

    def renew_lease(
        self, *, actor_id: str, task_id: str, worker_id: str,
        expected_version: int, expected_lease_generation: str | None = None,
        lease_seconds: int = 60, workload_credential: str | None = None,
    ) -> TaskRecord:
        """Renew the current worker lease with authorization and compare-and-swap."""
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:lease:renew", task_id):
            raise PermissionError("task lease renewal is not authorized.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        current = self.store.get(task_id)
        if current is None:
            raise KeyError("task not found.")
        if current.state != "running" or current.lease_owner != worker_id.strip():
            raise WorkflowTransitionError("only the current worker may renew a running task.")
        if not expected_lease_generation or current.lease_generation != expected_lease_generation:
            raise WorkflowConflict("worker lease generation changed; reload the claimed lease.")
        lease_generation, delegation_fence = self._verify_worker_credential(
            current, worker_id.strip(), workload_credential, "task:lease:renew"
        )
        renewed = self.store.renew_lease(
            task_id, worker_id=worker_id.strip(),
            expected_version=expected_version, lease_seconds=lease_seconds,
            expected_lease_generation=expected_lease_generation,
            delegation_fence=delegation_fence,
        )
        return self._record(renewed)

    def record_artifact(self, *, actor_id: str, task_id: str, expected_version: int, expected_lease_generation: str | None = None,
                        worker_id: str, artifact_type: str, reference: str,
                        metadata: dict[str, Any] | None = None,
                        workload_credential: str | None = None) -> TaskRecord:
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
        run = self.store.get_for_owner(task_id, owner_id=actor)
        if run is None:
            raise KeyError("task not found.")
        if run.state != "running":
            raise WorkflowTransitionError("artifacts can only be attached to a running task.")
        if not expected_lease_generation or run.lease_generation != expected_lease_generation:
            raise WorkflowConflict("worker lease generation changed; reload the claimed lease.")
        lease_generation, delegation_fence = self._verify_worker_credential(
            run, worker_id, workload_credential, "task:artifact"
        )
        self.store.append_task_event(task_id, kind="task.artifact", actor_id=actor,
                                     payload={"artifact_type": artifact_type, "reference": reference.strip(),
                                              "metadata": metadata},
                                     expected_version=expected_version,
                                     expected_lease_owner=worker_id,
                                     expected_lease_generation=expected_lease_generation,
                                     delegation_fence=delegation_fence)
        return self._record(self.store.get_for_owner(task_id, owner_id=actor))

    def complete(
        self, *, actor_id: str, task_id: str, expected_version: int,
        worker_id: str, result: dict[str, Any] | list[Any],
        expected_lease_generation: str | None = None,
        learning_owner_id: str | None = None,
        workload_credential: str | None = None,
    ) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:complete", task_id):
            raise PermissionError("task completion is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        learning_owner = None
        if learning_owner_id is not None:
            learning_owner = self._actor(learning_owner_id)
            if run.owner_hash != self.store.owner_digest(learning_owner):
                raise PermissionError("learning owner does not own this task.")
        if not isinstance(worker_id, str) or run.state != "running" or run.lease_owner != worker_id:
            raise WorkflowTransitionError("only the current worker may complete a running task.")
        if not run.lease_expires_at or datetime.fromisoformat(run.lease_expires_at) < datetime.now(timezone.utc):
            raise WorkflowConflict("expired lease cannot complete task.")
        if not expected_lease_generation or run.lease_generation != expected_lease_generation:
            raise WorkflowConflict("worker lease generation changed; reload the claimed lease.")
        lease_generation, delegation_fence = self._verify_worker_credential(
            run, worker_id, workload_credential, "task:complete"
        )
        completed = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="succeeded",
            result=result, event_kind="task.completed", actor_id=actor,
            event_payload={"state_version": expected_version + 1},
            expected_lease_owner=worker_id,
            expected_lease_generation=expected_lease_generation,
            delegation_fence=delegation_fence,
        )
        if learning_owner is not None:
            task_type, strategy_id = self._learning_context(run)
            self._record_experience(
                learning_owner, "success", task_type=task_type, strategy_id=strategy_id,
                source_event_id=f"{task_id}:completed:{completed.version}",
            )
        return self._record(completed)

    def fail(
        self, *, actor_id: str, task_id: str, expected_version: int,
        worker_id: str, error_code: str, expected_lease_generation: str | None = None,
        learning_owner_id: str | None = None,
        workload_credential: str | None = None,
    ) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:fail", task_id):
            raise PermissionError("task failure update is not authorized.")
        run = self.store.get(task_id)
        if run is None:
            raise KeyError("task not found.")
        learning_owner = None
        if learning_owner_id is not None:
            learning_owner = self._actor(learning_owner_id)
            if run.owner_hash != self.store.owner_digest(learning_owner):
                raise PermissionError("learning owner does not own this task.")
        if run.state != "running" or run.lease_owner != worker_id:
            raise WorkflowTransitionError("only the current worker may fail a running task.")
        if not run.lease_expires_at or datetime.fromisoformat(run.lease_expires_at) < datetime.now(timezone.utc):
            raise WorkflowConflict("expired lease cannot fail task.")
        if not expected_lease_generation or run.lease_generation != expected_lease_generation:
            raise WorkflowConflict("worker lease generation changed; reload the claimed lease.")
        lease_generation, delegation_fence = self._verify_worker_credential(
            run, worker_id, workload_credential, "task:fail"
        )
        if not isinstance(error_code, str) or not _CODE.fullmatch(error_code):
            raise ValueError("error_code must be a bounded identifier.")
        failed = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="failed",
            error_code=error_code, event_kind="task.failed", actor_id=actor,
            event_payload={"error_code": error_code, "state_version": expected_version + 1},
            expected_lease_owner=worker_id,
            expected_lease_generation=expected_lease_generation,
            delegation_fence=delegation_fence,
        )
        if learning_owner is not None:
            task_type, strategy_id = self._learning_context(run)
            self._record_experience(
                learning_owner, "failure", task_type=task_type, strategy_id=strategy_id,
                source_event_id=f"{task_id}:failed:{failed.version}",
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
        original = self.store.get_for_owner(task_id, owner_id=actor)
        if original is None:
            raise KeyError("task not found.")
        if original.version != expected_version:
            raise WorkflowConflict("task version changed; reload before retrying.")
        if original.state not in {"failed", "interrupted"}:
            raise WorkflowTransitionError("only failed or interrupted tasks can be retried.")
        # A stable key makes duplicate submissions for the same observed version idempotent.
        retry_key = self._owner_scoped_key(
            original.owner_hash or self.store.owner_digest(actor),
            f"retry:{original.run_id}:{expected_version}",
        )
        retried = self.store.create(
            idempotency_key=retry_key,
            workflow_name=original.workflow_name,
            definition=original.definition,
            owner_hash=original.owner_hash,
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
        interrupted = self.store.recover_expired_with_events(
            actor_id=actor, limit=limit, owner_id=owner_id,
        )
        return [self._record(run) for run in interrupted]

    def cancel(self, *, actor_id: str, task_id: str, expected_version: int) -> TaskRecord:
        actor = self._actor(actor_id)
        if not self._allowed(actor, "task:cancel", task_id):
            raise PermissionError("task cancellation is not authorized.")
        run = self.store.get_for_owner(task_id, owner_id=actor)
        if run is None:
            raise KeyError("task not found.")
        cancelled = self.store.transition_with_event(
            task_id, expected_version=expected_version, to_state="cancelled",
            error_code="cancelled", event_kind="task.cancelled", actor_id=actor,
            event_payload={"state_version": expected_version + 1},
        )
        return self._record(cancelled)
