"""Tenant-context adapter for the durable plan-monitor supervisor.

The existing supervisor enumerates only explicit owner-consented subscriptions.
This adapter resolves each subscription through trusted host code and invokes
one tenant-bound coordinator; subscription rows never supply tenant identity.
"""
from __future__ import annotations

from typing import Callable

from automation.task_ownership import TaskOwnerContext


class TenantPlanRecoveryMonitor:
    """Adapt owner/plan subscriptions to tenant-bound recovery coordinators."""

    def __init__(
        self,
        *,
        resolve_owner: Callable[[str, str], TaskOwnerContext],
        coordinator_factory: Callable[[TaskOwnerContext], object],
    ) -> None:
        if not callable(resolve_owner):
            raise TypeError("trusted tenant owner resolver is required")
        if not callable(coordinator_factory):
            raise TypeError("trusted tenant coordinator factory is required")
        self.resolve_owner = resolve_owner
        self.coordinator_factory = coordinator_factory

    def poll(self, *, owner_id: str, plan_id: str):
        """Recover one subscribed plan using its trusted tenant/principal context."""
        if (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 200 or "\x00" in owner_id
            or not isinstance(plan_id, str) or not plan_id.strip()
            or len(plan_id) > 128 or "\x00" in plan_id
        ):
            raise ValueError("subscription owner and plan identifiers are invalid")
        owner = self.resolve_owner(owner_id.strip(), plan_id.strip())
        if type(owner) is not TaskOwnerContext:
            raise TypeError("trusted owner resolver must return TaskOwnerContext")
        if owner.owner_principal_id != owner_id.strip():
            raise PermissionError("subscription principal does not match trusted owner")
        coordinator = self.coordinator_factory(owner)
        if getattr(coordinator, "owner", None) != owner:
            raise PermissionError("recovery coordinator is not bound to the resolved owner")
        recover = getattr(coordinator, "recover_plan", None)
        if not callable(recover):
            raise TypeError("tenant coordinator must expose recover_plan")
        recovered = recover(plan_id=plan_id.strip())
        if (
            getattr(recovered, "plan_id", None) != plan_id.strip()
            or getattr(recovered, "tenant_id", None) != owner.tenant_id
            or getattr(recovered, "owner_principal_id", None) != owner.owner_principal_id
        ):
            raise PermissionError("recovery result escaped the subscribed tenant plan")
        return recovered
