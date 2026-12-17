"""Opt-in PostgreSQL integration tests for owner operation coordination.

Set YUKI_TEST_POSTGRES_URL to a disposable test database. These tests create
unique owner IDs and intentionally retain their tombstones.
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest

from core.postgres_owner_operation_coordinator import (
    OwnerAdmissionClosed,
    OwnerDrainTimeout,
    PostgresOwnerOperationCoordinator,
    StaleOwnerLease,
)


DATABASE_URL = os.environ.get("YUKI_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="YUKI_TEST_POSTGRES_URL must point to a disposable PostgreSQL database",
)


@pytest.fixture
def coordinator():
    instance = PostgresOwnerOperationCoordinator(DATABASE_URL, min_pool_size=1, max_pool_size=3)
    try:
        yield instance
    finally:
        instance.close()


def _owner() -> str:
    return "test-owner-" + uuid4().hex


def test_lease_acquire_validate_renew_and_release(coordinator):
    owner = _owner()
    lease = coordinator.acquire(owner, "memory.read", ttl_seconds=30)
    coordinator.validate(lease)
    renewed = coordinator.renew(lease, ttl_seconds=45)
    assert renewed.lease_id == lease.lease_id
    assert renewed.generation == lease.generation
    coordinator.validate(renewed)
    assert coordinator.release(renewed) is True
    with pytest.raises(StaleOwnerLease):
        coordinator.validate(renewed)


def test_fence_closes_admission_and_drains_old_generation(coordinator):
    owner = _owner()
    lease = coordinator.acquire(owner, "memory.write", ttl_seconds=30)
    fence = coordinator.begin_fence(owner)
    assert fence.status == "fencing"
    with pytest.raises(OwnerAdmissionClosed):
        coordinator.acquire(owner, "memory.read")
    with pytest.raises(StaleOwnerLease):
        coordinator.validate(lease)
    with pytest.raises(OwnerDrainTimeout):
        coordinator.wait_for_drain(fence, timeout_seconds=1, poll_interval_seconds=1)
    coordinator.release(lease)
    coordinator.wait_for_drain(fence, timeout_seconds=2, poll_interval_seconds=0.1)
    erased = coordinator.mark_erased(fence)
    assert erased.status == "erased"
    assert coordinator.begin_fence(owner).status == "erased"
    with pytest.raises(OwnerAdmissionClosed):
        coordinator.acquire(owner, "memory.read")


def test_fence_retry_is_idempotent(coordinator):
    owner = _owner()
    first = coordinator.begin_fence(owner)
    second = coordinator.begin_fence(owner)
    assert first == second
