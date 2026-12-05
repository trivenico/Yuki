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

    def authorize(self, owner_id: str, action: str, actor_id: str = "") -> bool:
        """Authorize only allowlisted owner actions; unknowns and agents deny."""
        if not isinstance(owner_id, str) or owner_id != self._owner_id:
            return False
        if not isinstance(action, str) or action not in self._ACTIONS:
            return False
        # MissionProposalStore's trusted callback contract has no actor argument.
        # When a service supplies one, it must be the authenticated sole owner.
        if actor_id not in ("", self._owner_id):
            return False
        return True
