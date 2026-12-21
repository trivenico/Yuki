"""Validation tests for the durable owner-operation protocol contracts."""
import math
import pytest

from core.owner_operation_protocol import OwnerErasureFence, OwnerOperationLease


def test_lease_accepts_valid_owner_generation_and_purpose():
    lease = OwnerOperationLease("owner-a", "lease-1", 3, "memory.write", 1234.5)
    assert lease.owner_id == "owner-a"
    assert lease.generation == 3
    assert lease.purpose == "memory.write"


@pytest.mark.parametrize("kwargs", [
    {"owner_id": "", "lease_id": "l", "generation": 1, "purpose": "read", "expires_at": 1.0},
    {"owner_id": "o", "lease_id": "", "generation": 1, "purpose": "read", "expires_at": 1.0},
    {"owner_id": "o", "lease_id": "l", "generation": True, "purpose": "read", "expires_at": 1.0},
    {"owner_id": "o", "lease_id": "l", "generation": -1, "purpose": "read", "expires_at": 1.0},
    {"owner_id": "o", "lease_id": "l", "generation": 1, "purpose": "", "expires_at": 1.0},
    {"owner_id": "o", "lease_id": "l", "generation": 1, "purpose": "read", "expires_at": 0.0},
    {"owner_id": "o", "lease_id": "l", "generation": 1, "purpose": "read", "expires_at": math.inf},
    {"owner_id": "o", "lease_id": "l", "generation": 1, "purpose": "read", "expires_at": math.nan},
    {"owner_id": "o", "lease_id": "l", "generation": 1, "purpose": "read", "expires_at": True},
])
def test_lease_rejects_invalid_metadata(kwargs):
    with pytest.raises(ValueError):
        OwnerOperationLease(**kwargs)


def test_erasure_fence_accepts_fencing_and_erased_states():
    assert OwnerErasureFence("owner-a", "request-1", 4).state == "fencing"
    assert OwnerErasureFence("owner-a", "request-1", 4, "erased").state == "erased"


@pytest.mark.parametrize("owner,request,generation,state", [
    ("", "r", 1, "fencing"),
    ("o", "", 1, "fencing"),
    ("o", "r", 0, "fencing"),
    ("o", "r", True, "fencing"),
    ("o", "r", 1, "open"),
    ("o", "r", 1, []),
])
def test_erasure_fence_rejects_invalid_metadata(owner, request, generation, state):
    with pytest.raises(ValueError):
        OwnerErasureFence(owner, request, generation, state)