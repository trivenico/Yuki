from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

import providers.inference_challenge_store as challenge_module

from providers.inference_challenge_store import (
    InferenceChallengeError,
    InferenceChallengeStore,
)


@pytest.fixture
def store(tmp_path):
    return InferenceChallengeStore(tmp_path / "challenges.sqlite3")


def _issue(store, **overrides):
    values = {
        "server_id": "server-a",
        "process_generation": "generation-7",
        "candidate_id": "candidate-1",
        "provider_id": "llama_cpp",
        "model_id": "model-v2",
        "manifest_digest": "a" * 64,
        "artifact_digest": "b" * 64,
        "ttl_seconds": 45,
        "now": 1000,
    }
    values.update(overrides)
    return store.issue(**values)


def _consume(store, challenge, **overrides):
    values = {
        "nonce": challenge.nonce,
        "server_id": challenge.server_id,
        "process_generation": challenge.process_generation,
        "candidate_id": challenge.candidate_id,
        "provider_id": challenge.provider_id,
        "model_id": challenge.model_id,
        "manifest_digest": challenge.manifest_digest,
        "artifact_digest": challenge.artifact_digest,
        "now": 1010,
    }
    values.update(overrides)
    return store.consume(**values)


def test_issues_random_nonce_and_persists_only_hash(tmp_path, store):
    challenge = _issue(store)
    assert len(challenge.nonce) >= 40
    with sqlite3.connect(tmp_path / "challenges.sqlite3") as db:
        row = db.execute(
            "SELECT nonce_hash FROM inference_challenges"
        ).fetchone()
    assert row[0] != challenge.nonce
    assert len(row[0]) == 64
    assert store.pending_count(now=1000) == 1


def test_consumption_is_identity_bound_and_single_use(store):
    challenge = _issue(store)
    consumed = _consume(store, challenge)
    assert consumed.nonce == challenge.nonce
    assert store.pending_count(now=1010) == 0
    with pytest.raises(InferenceChallengeError, match="already consumed"):
        _consume(store, challenge)


@pytest.mark.parametrize("field,value", [
    ("server_id", "server-b"),
    ("process_generation", "generation-8"),
    ("candidate_id", "candidate-2"),
    ("provider_id", "other-provider"),
    ("model_id", "other-model"),
    ("manifest_digest", "c" * 64),
    ("artifact_digest", "d" * 64),
])
def test_rejects_identity_mismatch_without_consuming(store, field, value):
    challenge = _issue(store)
    with pytest.raises(InferenceChallengeError, match="identity"):
        _consume(store, challenge, **{field: value})
    _consume(store, challenge)


def test_expired_challenge_cannot_be_consumed(store):
    challenge = _issue(store, ttl_seconds=10)
    with pytest.raises(InferenceChallengeError, match="expired"):
        _consume(store, challenge, now=1011)


def test_challenge_expires_at_exact_boundary_is_valid(store):
    challenge = _issue(store, ttl_seconds=10)
    _consume(store, challenge, now=1010)


def test_pending_capacity_is_bounded(store):
    store.max_pending = 1
    _issue(store)
    with pytest.raises(InferenceChallengeError, match="capacity"):
        _issue(store)


def test_expired_and_consumed_rows_are_pruned_on_issue(store):
    first = _issue(store, ttl_seconds=1)
    _consume(store, first, now=1001)
    _issue(store, now=1002)
    with sqlite3.connect(store.database_path) as db:
        count = db.execute("SELECT COUNT(*) FROM inference_challenges").fetchone()[0]
    assert count == 1


def test_concurrent_consumers_have_exactly_one_winner(store):
    challenge = _issue(store)

    def attempt():
        try:
            _consume(store, challenge)
            return "consumed"
        except InferenceChallengeError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(lambda _index: attempt(), range(8)))
    assert outcomes.count("consumed") == 1
    assert outcomes.count("rejected") == 7


def test_reopened_store_preserves_single_use_state(tmp_path):
    path = tmp_path / "durable.sqlite3"
    first = InferenceChallengeStore(path)
    challenge = _issue(first)
    second = InferenceChallengeStore(path)
    _consume(second, challenge)
    with pytest.raises(InferenceChallengeError):
        _consume(first, challenge)


@pytest.mark.parametrize("kwargs", [
    {"ttl_seconds": True},
    {"ttl_seconds": 0},
    {"ttl_seconds": 301},
    {"now": True},
    {"manifest_digest": "A" * 64},
    {"artifact_digest": "not-a-digest"},
    {"process_generation": "../other-process"},
    {"candidate_id": "candidate/../other"},
    {"model_id": "org/../model"},
])
def test_rejects_invalid_challenge_inputs(store, kwargs):
    with pytest.raises(ValueError):
        _issue(store, **kwargs)



def test_process_restart_invalidates_only_that_generation(store):
    old = _issue(store, process_generation="generation-7")
    current = _issue(store, process_generation="generation-8")
    assert store.invalidate_process(
        server_id="server-a", process_generation="generation-7"
    ) == 1
    with pytest.raises(InferenceChallengeError, match="invalid"):
        _consume(store, old)
    _consume(store, current)


def test_server_invalidation_clears_all_pending_generations(store):
    first = _issue(store, server_id="server-a", process_generation="generation-7")
    second = _issue(store, server_id="server-a", process_generation="generation-8")
    other_server = _issue(store, server_id="server-b", process_generation="generation-1")
    assert store.invalidate_server("server-a") == 2
    with pytest.raises(InferenceChallengeError, match="invalid"):
        _consume(store, first)
    with pytest.raises(InferenceChallengeError, match="invalid"):
        _consume(store, second)
    _consume(store, other_server)


def test_candidate_revocation_invalidates_only_that_candidate(store):
    revoked = _issue(store, candidate_id="candidate-1")
    active = _issue(store, candidate_id="candidate-2")
    assert store.invalidate_candidate("candidate-1") == 1
    with pytest.raises(InferenceChallengeError, match="invalid"):
        _consume(store, revoked)
    _consume(store, active)


def test_invalidation_is_idempotent_and_does_not_revoke_consumed_rows(store):
    challenge = _issue(store)
    _consume(store, challenge)
    assert store.invalidate_server("server-a") == 0
    assert store.invalidate_server("server-a") == 0


def test_schema_initialization_closes_database_connection(tmp_path, monkeypatch):
    real_connect = sqlite3.connect
    opened = []

    class TrackingConnection(sqlite3.Connection):
        closed_by_caller = False

        def close(self):
            self.closed_by_caller = True
            super().close()

    def tracked_connect(*args, **kwargs):
        kwargs["factory"] = TrackingConnection
        connection = real_connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(challenge_module.sqlite3, "connect", tracked_connect)
    InferenceChallengeStore(tmp_path / "tracked.sqlite3")
    assert len(opened) == 1
    assert opened[0].closed_by_caller is True
