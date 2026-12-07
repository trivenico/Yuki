"""Trusted task ownership context resolution.

Defines the host-owned identity boundary for tenant-scoped task storage.
It deliberately does not infer a tenant from actor IDs, usernames, workflow
names, request payloads, or model output.

This context is metadata only. Storage methods must enforce ownership in SQL
within the same transaction as each operation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


class TaskOwnershipError(PermissionError):
    """Raised when authenticated task ownership cannot be established."""


def _identifier(value: Any, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 200
        or "\x00" in value
    ):
        raise ValueError(f"{field} must be non-empty bounded canonical text.")
    return value


@dataclass(frozen=True, slots=True)
class TaskOwnerContext:
    """Immutable tenant and principal identity resolved by trusted host code."""

    tenant_id: str
    owner_principal_id: str

    def __post_init__(self) -> None:
        _identifier(self.tenant_id, "tenant_id")
        _identifier(self.owner_principal_id, "owner_principal_id")


OwnerContextResolver = Callable[[Any], TaskOwnerContext]


def resolve_task_owner_context(
    request_context: Any,
    *,
    resolver: OwnerContextResolver,
) -> TaskOwnerContext:
    """Resolve identity only through a trusted host callback; fail closed.

    request_context must be extracted by trusted transport/authentication
    middleware (for example, a verified server-side session). This function
    never reads identity fields from the request body and never falls back to
    actor IDs or a default tenant.

    This resolver is a prerequisite contract, not a storage authorization
    boundary. Every repository operation must independently scope its SQL
    predicates to both returned identifiers.
    """
    if not callable(resolver):
        raise TypeError("resolver must be callable.")
    if request_context is None:
        raise TaskOwnershipError("authenticated task owner is required.")
    try:
        context = resolver(request_context)
    except Exception as exc:
        raise TaskOwnershipError("authenticated task owner could not be resolved.") from exc
    if type(context) is not TaskOwnerContext:
        raise TaskOwnershipError("trusted resolver must return TaskOwnerContext.")
    try:
        _identifier(context.tenant_id, "tenant_id")
        _identifier(context.owner_principal_id, "owner_principal_id")
    except (TypeError, ValueError) as exc:
        raise TaskOwnershipError("resolved task owner is invalid.") from exc
    return context
