"""Owner-scoped workflow management with fail-closed authorization."""
from __future__ import annotations

from typing import Any, Callable

from automation.workflow_approval import AuthenticatedPrincipal, WorkflowApprovalService
from automation.workflow_store import WorkflowRun, WorkflowRunStore, WorkflowTransitionError


class WorkflowManagementService:
    """Authenticated workflow operations; no global store reads cross this boundary."""

    READ = "workflow:read"
    CANCEL = "workflow:cancel"
    RETRY = "workflow:retry"

    def __init__(self, store: WorkflowRunStore, *, principal_resolver: Callable[[Any], AuthenticatedPrincipal], authorize: Callable[[AuthenticatedPrincipal, WorkflowRun, str], bool] | None = None):
        if not isinstance(store, WorkflowRunStore) or not callable(principal_resolver):
            raise ValueError("A workflow store and trusted principal resolver are required.")
        if authorize is not None and not callable(authorize):
            raise ValueError("authorize must be callable.")
        self.store = store
        self.principal_resolver = principal_resolver
        self.authorize = authorize
        self.approvals = WorkflowApprovalService(
            store, principal_resolver=principal_resolver,
            authorize=lambda principal, run: self._authorized(principal, run, "workflow:approve"),
        )

    def _principal(self, context: Any, permission: str) -> AuthenticatedPrincipal:
        principal = self.principal_resolver(context)
        if not isinstance(principal, AuthenticatedPrincipal):
            raise PermissionError("No trusted principal was resolved.")
        if (not isinstance(principal.actor_id, str) or not principal.actor_id.strip()
                or len(principal.actor_id) > 200
                or not isinstance(principal.permissions, frozenset)
                or permission not in principal.permissions):
            raise PermissionError("Workflow operation is not authorized.")
        return principal

    def _authorized(self, principal: AuthenticatedPrincipal, run: WorkflowRun, action: str) -> bool:
        if run.owner_hash == self.store.owner_digest(principal.actor_id):
            return True
        if self.authorize is None:
            return False
        try:
            return self.authorize(principal, run, action) is True
        except Exception:
            return False

    def _get_authorized_run(self, run_id: str, principal: AuthenticatedPrincipal, action: str) -> WorkflowRun:
        run = self.store.get_for_owner(run_id, owner_id=principal.actor_id)
        if run is not None:
            return run
        # Explicit resource authorization (for example, an administrator)
        # may cross the owner boundary; absent/failed authorization is hidden.
        candidate = self.store.get(run_id)
        if candidate is None or not self._authorized(principal, candidate, action):
            raise KeyError("workflow run not found.")
        return candidate

    def list(self, *, request_context: Any, state: str | None = None, limit: int = 50) -> list[WorkflowRun]:
        principal = self._principal(request_context, self.READ)
        return self.store.list_for_owner(owner_id=principal.actor_id, state=state, limit=limit)

    def get(self, run_id: str, *, request_context: Any) -> WorkflowRun:
        principal = self._principal(request_context, self.READ)
        return self._get_authorized_run(run_id, principal, self.READ)

    def approve(self, run_id: str, *, request_context: Any, expected_version: int) -> WorkflowRun:
        return self.approvals.approve(run_id, request_context=request_context, expected_version=expected_version)

    def cancel(self, run_id: str, *, request_context: Any, expected_version: int) -> WorkflowRun:
        principal = self._principal(request_context, self.CANCEL)
        run = self._get_authorized_run(run_id, principal, self.CANCEL)
        if run.state not in {"queued", "running", "waiting_approval", "failed"}:
            raise WorkflowTransitionError("workflow cannot be cancelled from its current state.")
        return self.store.transition_with_event(
            run_id, expected_version=expected_version, to_state="cancelled",
            event_kind="task.cancelled", actor_id=principal.actor_id,
            event_payload={"action": "cancel", "state_version": expected_version + 1},
            error_code="cancelled_by_owner",
        )

    def retry(self, run_id: str, *, request_context: Any, expected_version: int) -> WorkflowRun:
        principal = self._principal(request_context, self.RETRY)
        run = self._get_authorized_run(run_id, principal, self.RETRY)
        if run.state != "failed":
            raise WorkflowTransitionError("only failed workflows can be retried.")
        return self.store.transition_with_event(
            run_id, expected_version=expected_version, to_state="queued",
            event_kind="task.progress", actor_id=principal.actor_id,
            event_payload={"action": "retry", "state_version": expected_version + 1},
        )
