"""Authenticated tenant boundary for scheduled gate-first evidence recovery.

The scheduler receives an authenticated principal object and delegates tenant
resolution to an application-owned resolver. It never accepts an owner ID from
an API payload, queue message, or model-generated argument.
"""
from __future__ import annotations

from automation.gate_first_recovery_supervisor import (
    GateFirstCodingRecoverySupervisor,
    GateFirstRecoveryCycleReport,
)


class GateFirstRecoveryAuthorizationError(PermissionError):
    """The authenticated principal has no authorized recovery tenant."""


class GateFirstAuthenticatedRecoveryScheduler:
    """Resolve an authenticated principal to one tenant before recovery."""

    def __init__(self, *, supervisor: GateFirstCodingRecoverySupervisor,
                 resolve_owner) -> None:
        if not isinstance(supervisor, GateFirstCodingRecoverySupervisor):
            raise TypeError("supervisor must be a GateFirstCodingRecoverySupervisor")
        if not callable(resolve_owner):
            raise TypeError("trusted resolve_owner callback is required")
        self.supervisor = supervisor
        self._resolve_owner = resolve_owner

    def run_cycle(self, *, principal, max_tasks: int = 20,
                  scan_limit: int = 1000, should_stop=None) -> GateFirstRecoveryCycleReport:
        """Run a bounded cycle for the tenant bound to this authenticated principal.

        The principal is an opaque application-authenticated object. The
        resolver must validate its identity/session and return the canonical
        tenant owner ID; untrusted request fields must not be used as authority.
        """
        if principal is None:
            raise GateFirstRecoveryAuthorizationError("authenticated principal is required")
        try:
            owner_id = self._resolve_owner(principal)
        except Exception as exc:
            raise GateFirstRecoveryAuthorizationError(
                "principal is not authorized for evidence recovery"
            ) from exc
        if (not isinstance(owner_id, str) or not owner_id
                or owner_id != owner_id.strip() or len(owner_id) > 200
                or any(ord(character) < 32 or ord(character) == 127
                       for character in owner_id)):
            raise GateFirstRecoveryAuthorizationError(
                "principal is not authorized for evidence recovery"
            )
        # The resolver contract returns a canonical identity. Do not silently
        # normalize it: doing so can collapse distinct upstream identity values.
        return self.supervisor.run_cycle(
            owner_id=owner_id, max_tasks=max_tasks, scan_limit=scan_limit,
            should_stop=should_stop,
        )
