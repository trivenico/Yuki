"""Single-owner authorization boundary for mission and specialist workflows.

This adapter is intentionally limited to the single-human-owner product mode.
It never grants authority to a model or specialist identity and rejects unknown
actions. Request handlers must pass the owner ID resolved from the authenticated
server-side session; callers must never forward a model-supplied owner ID.
"""
from __future__ import annotations

from core.auth import SingleOwnerAuthService


class SingleOwnerMissionAuthorizer:
    """Fail-closed action allowlist bound to the sole bootstrapped owner."""

    WORKER_PRINCIPAL_ID = "yuki-specialist-worker"
    SUPERVISOR_PRINCIPAL_ID = "yuki-worker-supervisor"
    _WORKER_ACTIONS = frozenset({
        "task:read",
        "task:progress",
        "task:lease:renew",
        "task:artifact",
        "task:complete",
        "task:fail",
    })
    _ACTIONS = frozenset({
        "mission:propose",
        "mission:read",
        "mission:approve",
        "mission:materialize",
        "agent:read",
        "agent:plan",
        "agent:dispatch",
        "agent:register",
        "agent:manage",
        "agent:cancel",
        "agent:review:reconcile",
        "task:create",
        "task:list",
        "task:read",
        "task:approve",
        "task:cancel",
        "task:progress",
        "task:lease:renew",
        "task:artifact",
        "task:complete",
        "task:fail",
        "task:retry",
        "task:recover",
        "agent:delegation:reconcile",
    })

    def __init__(self, auth_service: SingleOwnerAuthService) -> None:
        if not isinstance(auth_service, SingleOwnerAuthService):
            raise TypeError("auth_service must be a SingleOwnerAuthService")
        users = auth_service.list_users()
        if len(users) != 1 or users[0].role != "admin":
            raise PermissionError("exactly one bootstrapped owner is required")
        self._owner_id = users[0].user_id

    @property
    def owner_id(self) -> str:
        return self._owner_id

    def authorize(self, principal_id: str, action: str, resource_id: str = "") -> bool:
        """Authorize an owner principal for an allowlisted action on a resource.

        The callback contract is (authenticated principal, action, resource ID).
        The third argument is NOT an actor identity: TaskRuntime and the
        coordinator pass task/plan/agent IDs there. Identity is checked solely
        against the first argument, which API services must derive from the
        authenticated server-side session, never from model output.
        """
        if not isinstance(principal_id, str) or principal_id != self._owner_id:
            return False
        if not isinstance(action, str) or action not in self._ACTIONS:
            return False
        if (not isinstance(resource_id, str) or len(resource_id) > 200
                or "\x00" in resource_id):
            return False
        return True

    def authorize_task_runtime(
        self, principal_id: str, action: str, resource_id: str = "",
    ) -> bool:
        """Separate owner task controls from the worker's minimal execution scope.

        The worker principal is an internal service identity configured by the
        host, never a browser/session identity or model-provided value. It can
        only update/read an already-claimed task; it cannot create, approve,
        retry, cancel, recover, list, or dispatch work. A separate supervisor
        service principal receives only task:recover for expired-lease journaling.
        """
        if principal_id == self.SUPERVISOR_PRINCIPAL_ID:
            return (
                isinstance(resource_id, str)
                and len(resource_id) <= 200
                and "\\x00" not in resource_id
                and action == "task:recover"
            )
        if principal_id == self.WORKER_PRINCIPAL_ID:
            return (
                isinstance(resource_id, str)
                and len(resource_id) <= 200
                and "\x00" not in resource_id
                and isinstance(action, str)
                and action in self._WORKER_ACTIONS
            )
        return self.authorize(principal_id, action, resource_id)
