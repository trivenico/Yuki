"""Opt-in multi-worker PostgreSQL tests for cloud consent grants.

Set YUKI_TEST_POSTGRES_URL to a disposable PostgreSQL database.
"""
from __future__ import annotations

import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest

from core.cloud_consent_store import PostgresCloudConsentStore


DATABASE_URL = os.environ.get("YUKI_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="YUKI_TEST_POSTGRES_URL must point to a disposable PostgreSQL database",
)


@pytest.fixture
def stores():
    first = PostgresCloudConsentStore(
        DATABASE_URL, min_pool_size=1, max_pool_size=3,
        require_tls=False, initialize_schema=True,
    )
    second = PostgresCloudConsentStore(
        DATABASE_URL, min_pool_size=1, max_pool_size=3,
        require_tls=False,
    )
    try:
        yield first, second
    finally:
        first.close()
        second.close()


def binding():
    return {
        "owner_id": "consent-test-" + uuid4().hex,
        "task_id": "task-" + uuid4().hex,
        "classification": "public",
        "prompt_digest": hashlib.sha256(uuid4().bytes).hexdigest(),
        "destination_digest": hashlib.sha256(b"test-provider:model:endpoint").hexdigest(),
    }


def test_postgres_health_requires_the_consent_schema(stores):
    first, _second = stores
    assert first.check_health() is True


def test_postgres_grant_is_single_use_across_independent_pools(stores):
    first, second = stores
    values = binding()
    token = first.issue(**values)
    assert second.consume(token=token, **values) is True
    assert first.consume(token=token, **values) is False


def test_postgres_concurrent_consumers_have_exactly_one_winner(stores):
    first, second = stores
    values = binding()
    token = first.issue(**values)
    barrier = Barrier(2)

    def consume(store):
        barrier.wait(timeout=5)
        return store.consume(token=token, **values)

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(consume, (first, second)))
    assert sorted(outcomes) == [False, True]


def test_postgres_revocation_is_visible_to_another_worker(stores):
    first, second = stores
    values = binding()
    token = first.issue(**values)
    assert second.revoke(token=token, owner_id=values["owner_id"]) is True
    assert first.consume(token=token, **values) is False


def test_postgres_grants_are_bound_to_owner_task_and_destination(stores):
    first, second = stores
    values = binding()
    token = first.issue(**values)
    wrong = values | {"task_id": "different-task"}
    assert second.consume(token=token, **wrong) is False
    assert second.consume(token=token, **values) is True



def test_postgres_binding_mismatches_do_not_consume_valid_grant(stores):
    first, second = stores
    values = binding()
    token = first.issue(**values)
    mismatches = (
        values | {"owner_id": "different-owner"},
        values | {"task_id": "different-task"},
        values | {"prompt_digest": hashlib.sha256(b"different prompt").hexdigest()},
        values | {"destination_digest": hashlib.sha256(b"different destination").hexdigest()},
    )
    for wrong in mismatches:
        assert second.consume(token=token, **wrong) is False
    with pytest.raises(ValueError):
        second.consume(token=token, **(values | {"classification": "internal"}))
    assert second.consume(token=token, **values) is True


def test_postgres_revocation_is_owner_scoped(stores):
    first, second = stores
    values = binding()
    token = first.issue(**values)
    assert second.revoke(token=token, owner_id="different-owner") is False
    assert first.consume(token=token, **values) is True


def test_postgres_expired_grant_cannot_be_consumed(stores):
    first, second = stores
    values = binding()
    token = first.issue(**values, ttl_seconds=1)
    time.sleep(1.1)
    assert second.consume(token=token, **values) is False
