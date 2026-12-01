from dataclasses import dataclass
from typing import Any, Callable

from automation.workflow_store import WorkflowRun, WorkflowRunStore


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    actor_id: str
    session_id: str
    permissions: frozenset[str]


class WorkflowApprovalService:
    APPROVE_PERMISSION = "workflow:approve"

    def __init__(
        self,
        store: WorkflowRunStore,
        *,
        principal_resolver: Callable[[Any], AuthenticatedPrincipal],
        authorize: Callable[[AuthenticatedPrincipal, WorkflowRun], bool] | None = None,
    ):
        if not callable(principal_resolver) or (authorize is not None and not callable(authorize)):
            raise ValueError("Resolver and optional authorizer must be callable.")
        self.store = store
        self.principal_resolver = principal_resolver
        self.authorize = authorize

    @staticmethod
    def _valid_identifier(value: Any, *, limit: int) -> bool:
        if (
            type(value) is not str
            or not value
            or value != value.strip()
            or len(value) > limit
            or chr(0) in value
        ):
            return False
        try:
            value.encode("utf-8", errors="strict")
        except UnicodeEncodeError:
            return False
        return True

    def approve(self, run_id: str, *, request_context: Any, expected_version: int) -> WorkflowRun:
        try:
            principal = self.principal_resolver(request_context)
        except Exception as exc:
            raise PermissionError("Trusted principal resolution failed closed.") from exc
        if not isinstance(principal, AuthenticatedPrincipal):
            raise PermissionError("No trusted principal was resolved.")
        if (
            not self._valid_identifier(principal.actor_id, limit=200)
            or not self._valid_identifier(principal.session_id, limit=512)
            or type(principal.permissions) is not frozenset
            or any(
                type(permission) is not str or not permission or len(permission) > 128
                or chr(0) in permission
                for permission in principal.permissions
            )
        ):
            raise PermissionError("Authenticated principal is incomplete or non-canonical.")
        if self.APPROVE_PERMISSION not in principal.permissions:
            raise PermissionError("Missing workflow approval permission.")
        run = self.store.get(run_id)
        if run is None:
            raise KeyError("Workflow run not found.")
        if not any(step.get("requires_approval", True) is True for step in run.definition):
            raise ValueError("Workflow does not require approval.")
        if self.authorize is not None:
            try:
                allowed = self.authorize(principal, run) is True
            except Exception as exc:
                raise PermissionError("Authorization failed closed.") from exc
            if not allowed:
                raise PermissionError("Principal cannot approve this workflow.")
        return self.store.approve(
            run_id,
            actor_id=principal.actor_id,
            session_id=principal.session_id,
            expected_version=expected_version,
        )
