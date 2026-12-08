"""Least-privilege in-process identity for the specialist worker service.

This is a host authorization primitive, not a human login or persistent account.
The host chooses the opaque actor ID and must keep it distinct from authenticated
user IDs. End-user request data must never select this identity.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore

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
            or self.actor_id != self.actor_id.strip()
            or len(self.actor_id) > 200
            or "\x00" in self.actor_id
        ):
            raise ValueError("worker_service_actor_id_invalid")

    @property
    def grants(self) -> frozenset[str]:
        """Return the canonical worker grants; callers cannot add permissions."""
        return WORKER_SERVICE_GRANTS

    def authorize(self, actor_id: str, action: str, task_id: str) -> bool:
        """Authorize only the exact host identity and fixed action allowlist.

        Recovery is the sole fleet-wide action and therefore requires an empty
        task ID. All task-scoped grants require a concrete bounded task ID.
        """
        if (
            not isinstance(actor_id, str)
            or actor_id != self.actor_id
            or not isinstance(action, str)
            or action not in WORKER_SERVICE_GRANTS
        ):
            return False
        if action == "task:recover":
            return task_id == ""
        return (
            isinstance(task_id, str)
            and bool(task_id.strip())
            and len(task_id) <= 200
            and "\x00" not in task_id
        )


def validate_worker_service_identity(
    service_principal: WorkerServicePrincipal,
    *,
    auth_service,
) -> WorkerServicePrincipal:
    """Fail startup if the reserved service actor collides with a human account.

    BuiltInAuthService is deliberately queried read-only; this does not create
    a login, session, or persistent service account.
    """
    if not isinstance(service_principal, WorkerServicePrincipal):
        raise TypeError("service_principal_invalid")
    list_users = getattr(auth_service, "list_users", None)
    if not callable(list_users):
        raise TypeError("auth_service_user_inventory_required")
    try:
        users = list_users()
        for user in users:
            user_id = getattr(user, "user_id", None)
            if not isinstance(user_id, str) or not user_id:
                raise ValueError("auth_service_user_inventory_invalid")
            if user_id == service_principal.actor_id:
                raise ValueError("worker_service_actor_id_conflicts_with_user")
    except ValueError:
        raise
    except Exception as exc:
        raise RuntimeError("worker_service_identity_validation_failed") from exc
    return service_principal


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


def build_worker_task_runtime(
    *,
    store: WorkflowRunStore,
    service_principal: WorkerServicePrincipal,
    auth_service,
    user_authorize: Callable[[str, str, str], bool],
) -> TaskRuntime:
    """Build the shared task facade with a reserved, validated worker identity.

    The caller must inject the exact WorkflowRunStore also used by the API's
    workflow surfaces. This factory never opens a second database connection
    or silently provisions a service account.
    """
    if not isinstance(store, WorkflowRunStore):
        raise TypeError("workflow_store_invalid")
    if not callable(user_authorize):
        raise TypeError("user_authorize_invalid")
    validate_worker_service_identity(service_principal, auth_service=auth_service)
    return TaskRuntime(
        store,
        authorize=compose_task_authorizer(
            service_principal, user_authorize=user_authorize,
        ),
    )
