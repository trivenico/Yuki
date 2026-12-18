"""Opt-in PostgreSQL integration tests for owner operation coordination.

Set YUKI_TEST_POSTGRES_URL to a disposable test database. These tests create
unique owner IDs and intentionally retain their tombstones.
"""
from __future__ import annotations

import os
import multiprocessing
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from core.postgres_owner_operation_coordinator import (
    OwnerAdmissionClosed,
    OwnerDrainTimeout,
    OwnerOperationError,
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



def _hold_context_transition_lock(database_url, owner_id, acquired, release):
    """Child-process helper proving advisory locks are cross-process."""
    instance = PostgresOwnerOperationCoordinator(
        database_url, min_pool_size=1, max_pool_size=1,
    )
    try:
        with instance.context_transition_lock(owner_id):
            acquired.set()
            release.wait(30)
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



def test_protected_side_effect_blocks_fence_until_transaction_finishes(coordinator):
    owner = _owner()
    lease = coordinator.acquire(owner, "memory.write", ttl_seconds=30)
    entered = threading.Event()
    finish = threading.Event()

    def protected_operation():
        with coordinator.protect(lease):
            entered.set()
            assert finish.wait(timeout=5)

    with ThreadPoolExecutor(max_workers=2) as executor:
        operation = executor.submit(protected_operation)
        assert entered.wait(timeout=5)
        fence_future = executor.submit(coordinator.begin_fence, owner)
        time.sleep(0.2)
        assert not fence_future.done(), "fencing must wait for protected transaction"
        finish.set()
        operation.result(timeout=5)
        fence = fence_future.result(timeout=5)

    assert fence.status == "fencing"
    coordinator.release(lease)
    coordinator.wait_for_drain(fence, timeout_seconds=2, poll_interval_seconds=0.1)
    assert coordinator.mark_erased(fence).status == "erased"


def test_protect_rejects_stale_lease(coordinator):
    owner = _owner()
    lease = coordinator.acquire(owner, "memory.read", ttl_seconds=30)
    coordinator.begin_fence(owner)
    with pytest.raises(StaleOwnerLease):
        with coordinator.protect(lease):
            pytest.fail("stale operation must never enter protected section")



def test_context_gate_drains_and_reopens_without_closing_owner_crud(coordinator):
    owner = _owner()
    lease = coordinator.acquire_context_use(owner, ttl_seconds=30)
    drain = coordinator.begin_context_drain(owner)
    assert drain["status"] == "draining"
    assert coordinator.context_drain_count(drain) == 1
    with pytest.raises(OwnerAdmissionClosed):
        coordinator.acquire_context_use(owner)
    # The separate owner-operation admission remains open for explicit CRUD.
    crud_lease = coordinator.acquire(owner, "memory.list", ttl_seconds=30)
    renewed = coordinator.renew_context_use(lease, ttl_seconds=30)
    assert renewed["generation"] == lease["generation"]
    with pytest.raises(OwnerOperationError):
        coordinator.reopen_context_gate(drain)
    coordinator.release_context_use(renewed)
    coordinator.wait_for_context_drain(drain, timeout_seconds=2, poll_interval_seconds=0.1)
    coordinator.reopen_context_gate(drain)
    next_lease = coordinator.acquire_context_use(owner, ttl_seconds=30)
    assert next_lease["generation"] == drain["generation"]
    coordinator.release_context_use(next_lease)
    coordinator.release(crud_lease)


def test_context_gate_drain_is_retryable_and_timeout_stays_closed(coordinator):
    owner = _owner()
    lease = coordinator.acquire_context_use(owner, ttl_seconds=30)
    drain = coordinator.begin_context_drain(owner)
    with pytest.raises(OwnerDrainTimeout):
        coordinator.wait_for_context_drain(
            drain, timeout_seconds=1, poll_interval_seconds=1
        )
    assert coordinator.begin_context_drain(owner) == drain
    with pytest.raises(OwnerAdmissionClosed):
        coordinator.acquire_context_use(owner)
    coordinator.release_context_use(lease)
    coordinator.wait_for_context_drain(drain, timeout_seconds=2, poll_interval_seconds=0.1)
    coordinator.reopen_context_gate(drain)


def test_context_gate_rejects_stale_lease_after_reopen(coordinator):
    owner = _owner()
    lease = coordinator.acquire_context_use(owner, ttl_seconds=30)
    drain = coordinator.begin_context_drain(owner)
    coordinator.release_context_use(lease)
    coordinator.wait_for_context_drain(drain, timeout_seconds=2, poll_interval_seconds=0.1)
    coordinator.reopen_context_gate(drain)
    with pytest.raises(StaleOwnerLease):
        coordinator.renew_context_use(lease, ttl_seconds=30)



def test_terminal_owner_erasure_also_waits_for_context_leases(coordinator):
    owner = _owner()
    context_lease = coordinator.acquire_context_use(owner, ttl_seconds=30)
    fence = coordinator.begin_fence(owner)
    with pytest.raises(OwnerDrainTimeout):
        coordinator.wait_for_drain(fence, timeout_seconds=1, poll_interval_seconds=1)
    with pytest.raises(StaleOwnerLease):
        coordinator.renew_context_use(context_lease, ttl_seconds=30)
    coordinator.release_context_use(context_lease)
    coordinator.wait_for_drain(fence, timeout_seconds=2, poll_interval_seconds=0.1)
    assert coordinator.mark_erased(fence).status == "erased"

def test_context_transition_lock_serializes_competing_workers(coordinator):
    owner = _owner()
    first_entered = threading.Event()
    release_first = threading.Event()
    second_entered = threading.Event()

    def first_worker():
        with coordinator.context_transition_lock(owner):
            first_entered.set()
            assert release_first.wait(timeout=5)

    def second_worker():
        with coordinator.context_transition_lock(owner):
            second_entered.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(first_worker)
        assert first_entered.wait(timeout=5)
        second = executor.submit(second_worker)
        time.sleep(0.2)
        assert not second_entered.is_set(), "second worker must wait for the owner transition lock"
        release_first.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert second_entered.is_set()


def test_context_transition_lock_releases_after_workflow_exception(coordinator):
    owner = _owner()
    with pytest.raises(RuntimeError, match="injected transition failure"):
        with coordinator.context_transition_lock(owner):
            raise RuntimeError("injected transition failure")

    # A second independent pool session must acquire the same advisory lock.
    with coordinator.context_transition_lock(owner):
        assert True

def test_context_transition_lock_serializes_independent_processes(coordinator):
    owner = _owner()
    context = multiprocessing.get_context("spawn")
    acquired = context.Event()
    release = context.Event()
    process = context.Process(
        target=_hold_context_transition_lock,
        args=(DATABASE_URL, owner, acquired, release),
    )
    process.start()
    try:
        assert acquired.wait(timeout=15), "child process did not acquire advisory lock"
        entered = threading.Event()

        def competing_worker():
            with coordinator.context_transition_lock(owner):
                entered.set()

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(competing_worker)
            time.sleep(0.3)
            assert not entered.is_set(), "separate process must wait for the PostgreSQL advisory lock"
            release.set()
            future.result(timeout=10)
        assert entered.is_set()
    finally:
        release.set()
        process.join(timeout=10)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
    assert process.exitcode == 0


def test_postgres_releases_transition_lock_after_owner_process_crash(coordinator):
    owner = _owner()
    context = multiprocessing.get_context("spawn")
    acquired = context.Event()
    release = context.Event()
    process = context.Process(
        target=_hold_context_transition_lock,
        args=(DATABASE_URL, owner, acquired, release),
    )
    process.start()
    try:
        assert acquired.wait(timeout=15), "child process did not acquire advisory lock"
        process.terminate()
        process.join(timeout=10)
        assert not process.is_alive(), "terminated lock owner process did not exit"

        # PostgreSQL owns the session lock, so process death must release it.
        with coordinator.context_transition_lock(owner):
            assert True
    finally:
        release.set()
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)


def test_expired_owner_operation_lease_does_not_block_erasure_drain(coordinator):
    owner = _owner()
    lease = coordinator.acquire(owner, "memory.write", ttl_seconds=1)
    fence = coordinator.begin_fence(owner)
    time.sleep(1.1)
    with pytest.raises(StaleOwnerLease):
        coordinator.validate(lease)
    coordinator.wait_for_drain(fence, timeout_seconds=3, poll_interval_seconds=0.05)
    assert coordinator.active_lease_count(fence) == 0
    assert coordinator.mark_erased(fence).status == "erased"


def test_expired_context_lease_does_not_block_context_gate_recovery(coordinator):
    owner = _owner()
    lease = coordinator.acquire_context_use(owner, ttl_seconds=1)
    drain = coordinator.begin_context_drain(owner)
    time.sleep(1.1)
    with pytest.raises(StaleOwnerLease):
        coordinator.renew_context_use(lease, ttl_seconds=30)
    coordinator.wait_for_context_drain(drain, timeout_seconds=3, poll_interval_seconds=0.05)
    assert coordinator.context_drain_count(drain) == 0
    coordinator.reopen_context_gate(drain)
    next_lease = coordinator.acquire_context_use(owner, ttl_seconds=30)
    coordinator.release_context_use(next_lease)




def test_memory_consent_defaults_disabled_and_persists_revision(coordinator):
    owner = _owner()
    assert coordinator.memory_context_enabled(owner) is False
    coordinator.set_memory_context_enabled(owner, True)
    assert coordinator.memory_context_enabled(owner) is True
    coordinator.set_memory_context_enabled(owner, False)
    assert coordinator.memory_context_enabled(owner) is False


def test_memory_consent_and_gate_reopen_commit_atomically(coordinator):
    owner = _owner()
    coordinator.memory_context_enabled(owner)
    drain = coordinator.begin_context_drain(owner)
    coordinator.wait_for_context_drain(drain, timeout_seconds=3, poll_interval_seconds=0.05)
    coordinator.commit_memory_context_transition(drain, True)
    assert coordinator.memory_context_enabled(owner) is True
    lease = coordinator.acquire_context_use(owner, ttl_seconds=30)
    coordinator.release_context_use(lease)


def test_atomic_consent_transition_refuses_active_context_lease(coordinator):
    owner = _owner()
    lease = coordinator.acquire_context_use(owner, ttl_seconds=30)
    drain = coordinator.begin_context_drain(owner)
    with pytest.raises(OwnerOperationError, match="owner_context_operations_still_active"):
        coordinator.commit_memory_context_transition(drain, True)
    assert coordinator.memory_context_enabled(owner) is False
    assert coordinator.context_drain_count(drain) == 1
    coordinator.release_context_use(lease)
    coordinator.wait_for_context_drain(drain, timeout_seconds=3, poll_interval_seconds=0.05)
    coordinator.commit_memory_context_transition(drain, True)
    assert coordinator.memory_context_enabled(owner) is True


def test_atomic_consent_transition_rejects_stale_drain_without_mutation(coordinator):
    owner = _owner()
    stale = coordinator.begin_context_drain(owner)
    coordinator.begin_context_drain(owner)  # idempotent current drain token
    coordinator.reopen_context_gate(stale)
    # Start a fresh generation; the old token must no longer be accepted.
    current = coordinator.begin_context_drain(owner)
    assert current["generation"] > stale["generation"]
    with pytest.raises(StaleOwnerLease):
        coordinator.commit_memory_context_transition(stale, True)
    assert coordinator.memory_context_enabled(owner) is False
    coordinator.reopen_context_gate(current)


def test_schema_v1_upgrades_additively_to_v3_without_losing_consent(coordinator):
    owner = _owner()
    coordinator.set_memory_context_enabled(owner, True)
    with coordinator._pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                "UPDATE yuki_owner_coordinator_schema SET version = 1 WHERE singleton = TRUE"
            )
    upgraded = PostgresOwnerOperationCoordinator(
        DATABASE_URL, min_pool_size=1, max_pool_size=2,
    )
    try:
        assert upgraded.memory_context_enabled(owner) is True
        with upgraded._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT version FROM yuki_owner_coordinator_schema WHERE singleton = TRUE"
                ).fetchone()
                assert row["version"] == PostgresOwnerOperationCoordinator.SCHEMA_VERSION == 3
    finally:
        upgraded.close()



def test_owner_audit_chain_appends_and_verifies_per_owner(coordinator):
    owner = _owner()
    other = _owner()
    digest = "a" * 64
    first = coordinator.append_owner_audit_event(
        owner, "memory.read", payload_digest=digest, actor_id=owner,
        correlation_id="request-1",
    )
    second = coordinator.append_owner_audit_event(
        owner, "memory.write", payload_digest="b" * 64, actor_id=owner,
    )
    isolated = coordinator.append_owner_audit_event(
        other, "memory.read", payload_digest=digest,
    )
    assert first["sequence"] == 1
    assert second["sequence"] == 2
    assert second["previous_hash"] == first["event_hash"]
    assert isolated["sequence"] == 1
    assert coordinator.verify_owner_audit_chain(owner)["valid"] is True
    assert coordinator.verify_owner_audit_chain(other)["valid"] is True


def test_owner_audit_chain_detects_tampered_event(coordinator):
    owner = _owner()
    event = coordinator.append_owner_audit_event(
        owner, "memory.read", payload_digest="c" * 64,
    )
    with coordinator._pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                """UPDATE yuki_owner_audit_events SET event_type = %s
                WHERE owner_id = %s AND sequence = %s""",
                ("memory.write", owner, event["sequence"]),
            )
    result = coordinator.verify_owner_audit_chain(owner)
    assert result["valid"] is False
    assert result["reason"] == "event_hash_mismatch"


def test_concurrent_owner_audit_appends_have_unique_contiguous_sequences(coordinator):
    owner = _owner()
    def append(index):
        return coordinator.append_owner_audit_event(
            owner, "task.completed", payload_digest=(format(index, "064x")),
        )
    with ThreadPoolExecutor(max_workers=3) as executor:
        events = list(executor.map(append, range(12)))
    assert sorted(event["sequence"] for event in events) == list(range(1, 13))
    assert coordinator.verify_owner_audit_chain(owner)["verified_events"] == 12


def test_consent_transition_and_audit_event_commit_together(coordinator):
    owner = _owner()
    drain = coordinator.begin_context_drain(owner)
    coordinator.wait_for_context_drain(drain, timeout_seconds=3, poll_interval_seconds=0.05)
    coordinator.commit_memory_context_transition(drain, True)
    assert coordinator.memory_context_enabled(owner) is True
    verification = coordinator.verify_owner_audit_chain(owner)
    assert verification["valid"] is True
    assert verification["verified_events"] == 1



def test_owner_audit_chain_detects_tail_truncation(coordinator):
    owner = _owner()
    coordinator.append_owner_audit_event(owner, "memory.read", payload_digest="d" * 64)
    coordinator.append_owner_audit_event(owner, "memory.write", payload_digest="e" * 64)
    with coordinator._pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                "DELETE FROM yuki_owner_audit_events WHERE owner_id = %s AND sequence = 2",
                (owner,),
            )
    result = coordinator.verify_owner_audit_chain(owner)
    assert result["valid"] is False
    assert result["reason"] == "head_mismatch"



def test_schema_v2_upgrades_additively_to_v3_audit_tables(coordinator):
    owner = _owner()
    coordinator.set_memory_context_enabled(owner, True)
    with coordinator._pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                "UPDATE yuki_owner_coordinator_schema SET version = 2 WHERE singleton = TRUE"
            )
    upgraded = PostgresOwnerOperationCoordinator(
        DATABASE_URL, min_pool_size=1, max_pool_size=2,
    )
    try:
        assert upgraded.memory_context_enabled(owner) is True
        event = upgraded.append_owner_audit_event(
            owner, "schema.upgraded", payload_digest="f" * 64,
        )
        assert event["sequence"] == 1
        assert upgraded.verify_owner_audit_chain(owner)["valid"] is True
        with upgraded._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT version FROM yuki_owner_coordinator_schema WHERE singleton = TRUE"
                ).fetchone()
                assert row["version"] == PostgresOwnerOperationCoordinator.SCHEMA_VERSION == 3
    finally:
        upgraded.close()
