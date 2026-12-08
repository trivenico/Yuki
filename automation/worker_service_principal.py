"""Least-privilege in-process identity for the specialist worker service.

This is a host authorization primitive, not a human login or persistent account.
The host chooses the opaque actor ID and must keep it distinct from authenticated
user IDs. End-user request data must never select this identity.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

WORKER_SERVICE_GRANTS = frozenset({
    "task:recover",
    "task:progress:any",
    "task:lease:renew:any",
    "task:complete:any",
    "task:fail:any",
})


@dataclass(frozen=True)
class WorkerServicePrincipal:
    """Fixed actor identity with a non-extensible worker permission set."""

    actor_id: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.actor_id, str)
            or not self.actor_id.strip()
            or len(self.actor_id) > 200
            or "\x00" in self.actor_id
        ):
            raise ValueError("worker_service_actor_id_invalid")

    @property
    def grants(self) -> frozenset[str]:
        """Return the canonical worker grants; callers cannot add permissions."""
        return WORKER_SERVICE_GRANTS

    def authorize(self, actor_id: str, action: str, task_id: str) -> bool:
        """Authorize only the exact host-owned identity and fixed action allowlist."""
        return (
            actor_id == self.actor_id
            and isinstance(action, str)
            and action in WORKER_SERVICE_GRANTS
            and isinstance(task_id, str)
        )


def compose_task_authorizer(
    service_principal: WorkerServicePrincipal,
    *,
    user_authorize: Callable[[str, str, str], bool] | None = None,
) -> Callable[[str, str, str], bool]:
    """Combine a worker identity with the host's ordinary user authorization.

    The reserved worker actor is handled exclusively by the fixed service
    allowlist. It is never passed through the user policy, which could otherwise
    accidentally grant it broader human permissions. All other actors are
    delegated to the host's user policy; policy errors fail closed.
    """
    if not isinstance(service_principal, WorkerServicePrincipal):
        raise TypeError("service_principal_invalid")
    if user_authorize is not None and not callable(user_authorize):
        raise TypeError("user_authorize_invalid")

    def authorize(actor_id: str, action: str, task_id: str) -> bool:
        if actor_id == service_principal.actor_id:
            return service_principal.authorize(actor_id, action, task_id)
        if user_authorize is None:
            return False
        try:
            return user_authorize(actor_id, action, task_id) is True
        except Exception:
            return False

    return authorize
