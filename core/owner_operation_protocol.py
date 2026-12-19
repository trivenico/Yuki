"""Typed contracts for durable, owner-scoped operation admission.

This module defines the boundary shared by storage adapters, memory, learning,
and account erasure. It intentionally contains no in-memory fallback: concrete
implementations must provide durable cross-process semantics.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Protocol, runtime_checkable


class OwnerAdmissionError(RuntimeError):
    """Owner work is fenced, stale, expired, or otherwise not admissible."""


@dataclass(frozen=True, slots=True)
class OwnerOperationLease:
    """Unforgeable-by-convention lease metadata returned by the authority."""

    owner_id: str
    lease_id: str
    generation: int
    purpose: str
    expires_at: float

    def __post_init__(self) -> None:
        if not isinstance(self.owner_id, str) or not self.owner_id.strip():
            raise ValueError("owner_operation_lease_owner_invalid")
        if not isinstance(self.lease_id, str) or not self.lease_id.strip():
            raise ValueError("owner_operation_lease_id_invalid")
        if type(self.generation) is not int or self.generation < 0:
            raise ValueError("owner_operation_lease_generation_invalid")
        if not isinstance(self.purpose, str) or not self.purpose.strip():
            raise ValueError("owner_operation_lease_purpose_invalid")
        if (type(self.expires_at) not in (int, float)
                or not math.isfinite(self.expires_at) or self.expires_at <= 0):
            raise ValueError("owner_operation_lease_expiry_invalid")


@dataclass(frozen=True, slots=True)
class OwnerErasureFence:
    """Durable fence receipt; the same request is used for restart recovery."""

    owner_id: str
    request_id: str
    generation: int
    state: str = "fencing"

    def __post_init__(self) -> None:
        if not isinstance(self.owner_id, str) or not self.owner_id.strip():
            raise ValueError("owner_erasure_fence_owner_invalid")
        if not isinstance(self.request_id, str) or not self.request_id.strip():
            raise ValueError("owner_erasure_fence_request_invalid")
        if type(self.generation) is not int or self.generation < 1:
            raise ValueError("owner_erasure_fence_generation_invalid")
        if not isinstance(self.state, str) or self.state not in {"fencing", "erased"}:
            raise ValueError("owner_erasure_fence_state_invalid")


@runtime_checkable
class OwnerOperationCoordinator(Protocol):
    """Durable admission authority; no process-local substitute is permitted."""

    def acquire(self, owner_id: str, purpose: str, *, ttl_seconds: float = 30.0) -> OwnerOperationLease:
        """Acquire a purpose-scoped lease for the current owner generation."""
        ...

    def renew(self, lease: OwnerOperationLease, *, ttl_seconds: float = 30.0) -> OwnerOperationLease:
        """Renew only a live lease from the current owner generation."""
        ...

    def validate(self, lease: OwnerOperationLease, *, purpose: str | None = None) -> None:
        """Fail closed for stale, expired, fenced, or wrong-purpose leases."""
        ...

    def validate_at_commit(self, lease: OwnerOperationLease, *, purpose: str | None = None) -> None:
        """Validate while the resource commit boundary is held by its adapter."""
        ...

    def release(self, lease: OwnerOperationLease) -> None:
        """Idempotently release a lease owned by this coordinator."""
        ...

    def begin_fence(self, owner_id: str, request_id: str) -> OwnerErasureFence:
        """Atomically close admission and advance the owner generation."""
        ...

    def wait_for_drain(self, fence: OwnerErasureFence, *, timeout_seconds: float) -> None:
        """Wait for active leases; timeout must leave admission closed."""
        ...

    def mark_erased(self, fence: OwnerErasureFence) -> OwnerErasureFence:
        """Mark terminal erasure only after every resource confirms cleanup."""
        ...


__all__ = [
    "OwnerAdmissionError",
    "OwnerErasureFence",
    "OwnerOperationCoordinator",
    "OwnerOperationLease",
]