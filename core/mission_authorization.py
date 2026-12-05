"""Single-owner authorization adapter for mission and specialist runtimes.

The authenticated HTTP layer supplies the owner ID. This adapter binds every
mission/task authorization callback to the one configured owner and a closed
set of known actions. It does not infer authority from model output.
"""
from __future__ import annotations

import hmac

from core.auth import SingleOwnerAuthService


_ALLOWED_ACTIONS = frozenset({
    "mission:propose", "mission:read", "mission:approve", "mission:materialize",
    "agent:register", "agent:manage", "agent:read", "agent:plan",
    "agent:dispatch", "agent:cancel", "agent:review:reconcile",
    "agent:delegation:reconcile",
    "task:create", "task:list", "task:read", "task:approve", "task:cancel",
    "task:progress", "task:lease:renew", "task:artifact", "task:complete",
    "task:fail", "task:retry", "task:recover",
})


class SingleOwnerMissionAuthorizer:
    """Fail-closed callback shared by mission, coordinator and task services.

    The configured auth database must contain exactly one administrator.
    Callers must pass that authenticated user's stable ID as actor/owner. Unknown
    actions, malformed identities and resources are denied.
    """

    def __init__(self, auth_service: SingleOwnerAuthService) -> None:
        if not isinstance(auth_service, SingleOwnerAuthService):
            raise TypeError("auth_service must be a SingleOwnerAuthService")
        users = auth_service.list_users()
        if len(users) != 1 or users[0].role != "admin":
            raise RuntimeError("single_owner_mission_authorization_requires_one_admin")
        self._owner_id = users[0].user_id

    @property
    def owner_id(self) -> str:
        return self._owner_id

    def __call__(self, actor_id: str, action: str, resource_id: str = "") -> bool:
        if not isinstance(actor_id, str) or not isinstance(action, str):
            return False
        if not actor_id or len(actor_id) > 200 or "\x00" in actor_id:
            return False
        if action not in _ALLOWED_ACTIONS:
            return False
        if not isinstance(resource_id, str) or len(resource_id) > 200 or "\x00" in resource_id:
            return False
        return hmac.compare_digest(actor_id, self._owner_id)
