"""Regression tests for the owner-scoped research experiment journal."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from evaluation.candidate_registry import CandidateConflict, CandidateRegistry
from evaluation.model_eval import EvalCase, ModelEvaluator
from evaluation.run_store import EvaluationRunStore
from evaluation.execution_receipt_store import ExecutionReceiptStore

from evaluation.research_experiments import (
    ResearchExperimentConflict,
    ResearchExperimentJournal,
)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()



def _evaluation_store(tmp_path, *, owner="owner-a", candidate="candidate-v1",
                      benchmark="assistant-quality", version=1,
                      benchmark_digest=None, suffix="one", candidate_digest=None):
    store = EvaluationRunStore(tmp_path / f"evaluation-{suffix}.sqlite3")
    digest = benchmark_digest or _digest("benchmark-v1")
    report = ModelEvaluator().run(
        candidate, lambda prompt: "verified evaluation response",
        [EvalCase("case-1", "reasoning", "Evaluate the candidate.")],
    )
    run = store.record(
        owner_id=owner, idempotency_key="evaluation-1",
        benchmark_id=benchmark, benchmark_version=version,
        benchmark_digest=digest, candidate_id=candidate,
        candidate_digest=candidate_digest or _digest(candidate),
        provider_id="local", model_id="test-model",
        environment={"platform": "test"}, report=report,
    )
    return store, run


def _create(journal: ResearchExperimentJournal, *, owner: str = "owner-a", key: str = "request-1"):
    return journal.create(
        owner_id=owner, idempotency_key=key,
        hypothesis="A narrower prompt improves factual coverage.",
        objective="Improve benchmark factuality without reducing safety.",
        benchmark_id="assistant-quality", benchmark_version=1,
        benchmark_digest=_digest("benchmark-v1"),
        baseline_candidate_id="baseline-v1", candidate_id="candidate-v1",
        candidate_digest=_digest("candidate-v1"),
    )


def test_create_is_durable_and_starts_with_proposed_event(tmp_path):
    path = tmp_path / "experiments.sqlite3"
    journal = ResearchExperimentJournal(path)
    created = _create(journal)
    reopened = ResearchExperimentJournal(path).get(owner_id="owner-a", experiment_id=created.experiment_id)
    assert reopened == created
    assert reopened.status == "proposed"
    assert reopened.event_count == 1
    assert ResearchExperimentJournal.verify(reopened)


def test_idempotent_create_returns_same_record(tmp_path):
    journal = ResearchExperimentJournal(tmp_path / "experiments.sqlite3")
    first = _create(journal)
    second = _create(journal)
    assert second == first


def test_idempotency_key_conflict_rejected(tmp_path):
    journal = ResearchExperimentJournal(tmp_path / "experiments.sqlite3")
    _create(journal)
    with pytest.raises(ResearchExperimentConflict):
        journal.create(
            owner_id="owner-a", idempotency_key="request-1",
            hypothesis="Different hypothesis", objective="Different objective",
            benchmark_id="assistant-quality", benchmark_version=1,
            benchmark_digest=_digest("benchmark-v1"),
            baseline_candidate_id="baseline-v1", candidate_id="candidate-v1",
            candidate_digest=_digest("candidate-v1"),
        )


def test_records_are_owner_scoped(tmp_path):
    journal = ResearchExperimentJournal(tmp_path / "experiments.sqlite3")
    created = _create(journal)
    with pytest.raises(KeyError):
        journal.get(owner_id="owner-b", experiment_id=created.experiment_id)
    assert journal.list(owner_id="owner-b") == ()


def test_transition_appends_event_and_verifies_evaluation_run(tmp_path):
    path = tmp_path / "experiments.sqlite3"
    evaluation_store, run = _evaluation_store(tmp_path)
    candidate_registry = CandidateRegistry(tmp_path / "candidates.sqlite3")
    candidate_registry.register_artifact(
        owner_id="owner-a", candidate_id="candidate-v1", artifact_type="prompt",
        artifact_bytes=b"candidate-v1",
    )
    journal = ResearchExperimentJournal(
        path, evaluation_run_store=evaluation_store, candidate_registry=candidate_registry,
    )
    created = _create(journal)
    queued = journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="queued")
    running = journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="running")
    with pytest.raises(ValueError, match="execution_receipt_id"):
        journal.transition(
            owner_id="owner-a", experiment_id=created.experiment_id,
            to_status="evaluated", evaluation_run_id=run.run_id,
        )
    reopened = ResearchExperimentJournal(
        path, evaluation_run_store=evaluation_store, candidate_registry=candidate_registry,
    ).get(owner_id="owner-a", experiment_id=created.experiment_id)
    assert (queued.status, running.status, reopened.status) == ("queued", "running", "running")
    assert reopened.event_count == 3




def test_transition_rejects_existing_corrupted_event_chain(tmp_path):
    path = tmp_path / "tampered-experiments.sqlite3"
    journal = ResearchExperimentJournal(path)
    created = _create(journal)
    journal.transition(
        owner_id="owner-a", experiment_id=created.experiment_id, to_status="queued",
    )
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE research_experiment_events SET note=? WHERE experiment_id=? AND sequence=2",
            ("tampered after persistence", created.experiment_id),
        )
    with pytest.raises(ResearchExperimentConflict, match="integrity verification"):
        journal.transition(
            owner_id="owner-a", experiment_id=created.experiment_id, to_status="running",
        )


def test_valid_signed_receipt_is_persisted_with_evaluated_lifecycle_event(tmp_path):
    evaluation_store, run = _evaluation_store(tmp_path)
    candidate_registry = CandidateRegistry(tmp_path / "receipt-candidates.sqlite3")
    candidate_registry.register_artifact(
        owner_id="owner-a", candidate_id="candidate-v1", artifact_type="prompt",
        artifact_bytes=b"candidate-v1",
    )
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    receipt_store = ExecutionReceiptStore(
        tmp_path / "execution-receipts.sqlite3",
        trusted_runner_keys={"runner-key-1": public_key},
    )
    runner_config_digest = _digest("trusted-runner-config")
    manifest_digest = _digest("execution-manifest")
    journal = ResearchExperimentJournal(
        tmp_path / "receipt-experiments.sqlite3",
        evaluation_run_store=evaluation_store,
        candidate_registry=candidate_registry,
        execution_receipt_store=receipt_store,
        trusted_runner_id="runner-1",
        trusted_runner_key_id="runner-key-1",
        runner_config_digest=runner_config_digest,
        manifest_digest=manifest_digest,
    )
    experiment = _create(journal)
    now = int(time.time())
    challenge = receipt_store.issue(
        owner_id="owner-a", experiment_id=experiment.experiment_id,
        evaluation_run_id=run.run_id, candidate_digest=experiment.candidate_digest,
        benchmark_digest=experiment.benchmark_digest,
        runner_config_digest=runner_config_digest, manifest_digest=manifest_digest,
        key_id="runner-key-1", candidate_id=experiment.candidate_id,
        benchmark_id=experiment.benchmark_id,
        benchmark_version=experiment.benchmark_version, runner_id="runner-1",
        ttl_seconds=300, now_unix=now - 2,
    )
    claims = {
        "schema_version": 2, "key_id": "runner-key-1",
        "nonce": challenge.nonce, "owner_id": "owner-a",
        "experiment_id": experiment.experiment_id,
        "evaluation_run_id": run.run_id,
        "candidate_id": experiment.candidate_id,
        "candidate_digest": experiment.candidate_digest,
        "benchmark_id": experiment.benchmark_id,
        "benchmark_version": experiment.benchmark_version,
        "benchmark_digest": experiment.benchmark_digest,
        "runner_id": "runner-1", "runner_version": "1.0",
        "runner_config_digest": runner_config_digest,
        "manifest_digest": manifest_digest, "runtime_instance_id": "runtime-1",
        "status": "succeeded", "started_at_unix": now - 2,
        "completed_at_unix": now - 1,
        "output_digest": _digest("runner-output"),
        "metrics_digest": _digest("runner-metrics"),
    }
    payload = json.dumps(
        claims, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")
    signature = private_key.sign(payload)
    receipt = receipt_store.verify_and_record(
        payload=payload, signature=signature,
        expected_key_id="runner-key-1", expected_nonce=challenge.nonce,
        expected_owner_id="owner-a", expected_experiment_id=experiment.experiment_id,
        expected_evaluation_run_id=run.run_id, expected_candidate_id=experiment.candidate_id,
        expected_candidate_digest=experiment.candidate_digest,
        expected_benchmark_id=experiment.benchmark_id,
        expected_benchmark_version=experiment.benchmark_version,
        expected_benchmark_digest=experiment.benchmark_digest,
        expected_runner_id="runner-1",
        expected_runner_config_digest=runner_config_digest,
        expected_manifest_digest=manifest_digest, now_unix=now,
    )
    journal.transition(
        owner_id="owner-a", experiment_id=experiment.experiment_id, to_status="queued",
    )
    journal.transition(
        owner_id="owner-a", experiment_id=experiment.experiment_id, to_status="running",
    )
    evaluated = journal.transition(
        owner_id="owner-a", experiment_id=experiment.experiment_id,
        to_status="evaluated", evaluation_run_id=run.run_id,
        execution_receipt_id=receipt.receipt_id,
    )
    reopened = ResearchExperimentJournal(
        tmp_path / "receipt-experiments.sqlite3",
        evaluation_run_store=evaluation_store,
        candidate_registry=candidate_registry,
        execution_receipt_store=receipt_store,
        trusted_runner_id="runner-1",
        trusted_runner_key_id="runner-key-1",
        runner_config_digest=runner_config_digest,
        manifest_digest=manifest_digest,
    ).get(owner_id="owner-a", experiment_id=experiment.experiment_id)
    assert evaluated.status == "evaluated"
    assert reopened.evaluation_run_id == run.run_id
    assert reopened.execution_receipt_id == receipt.receipt_id
    assert reopened.event_count == 4
    with sqlite3.connect(tmp_path / "receipt-experiments.sqlite3") as db:
        event = db.execute(
            "SELECT evaluation_run_id, execution_receipt_id FROM research_experiment_events "
            "WHERE experiment_id=? AND to_status='evaluated'",
            (experiment.experiment_id,),
        ).fetchone()
    assert event == (run.run_id, receipt.receipt_id)

def test_evaluated_rejects_missing_candidate_artifact_bytes(tmp_path):
    store, run = _evaluation_store(tmp_path)
    candidate_registry = CandidateRegistry(tmp_path / "digest-only-candidates.sqlite3")
    candidate_registry.register(
        owner_id="owner-a", candidate_id="candidate-v1", artifact_type="prompt",
        content_digest=_digest("candidate-v1"),
    )
    journal = ResearchExperimentJournal(
        tmp_path / "experiments.sqlite3",
        evaluation_run_store=store, candidate_registry=candidate_registry,
    )
    experiment = _create(journal)
    journal.transition(owner_id="owner-a", experiment_id=experiment.experiment_id, to_status="queued")
    journal.transition(owner_id="owner-a", experiment_id=experiment.experiment_id, to_status="running")
    with pytest.raises(ResearchExperimentConflict, match="artifact"):
        journal.transition(
            owner_id="owner-a", experiment_id=experiment.experiment_id,
            to_status="evaluated", evaluation_run_id=run.run_id,
        )


def test_invalid_transition_and_terminal_rewrite_rejected(tmp_path):
    journal = ResearchExperimentJournal(tmp_path / "experiments.sqlite3")
    created = _create(journal)
    with pytest.raises(ResearchExperimentConflict):
        journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="running")
    journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="cancelled")
    with pytest.raises(ResearchExperimentConflict):
        journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="queued")


def test_evaluated_requires_verified_run_store_and_reference(tmp_path):
    path = tmp_path / "experiments.sqlite3"
    journal = ResearchExperimentJournal(path)
    created = _create(journal)
    journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="queued")
    journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="running")
    with pytest.raises(ValueError):
        journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="evaluated")
    with pytest.raises(ResearchExperimentConflict):
        journal.transition(
            owner_id="owner-a", experiment_id=created.experiment_id,
            to_status="evaluated", evaluation_run_id="caller-supplied-run", execution_receipt_id="unavailable-receipt",
        )
    # A verified run establishes report integrity and matching metadata, not
    # that candidate code executed in a trusted isolated environment.
    store, run = _evaluation_store(tmp_path)
    candidate_registry = CandidateRegistry(tmp_path / "verified-candidates.sqlite3")
    candidate_registry.register_artifact(
        owner_id="owner-a", candidate_id="candidate-v1", artifact_type="prompt",
        artifact_bytes=b"candidate-v1",
    )
    verified_journal = ResearchExperimentJournal(
        path, evaluation_run_store=store, candidate_registry=candidate_registry,
    )
    with pytest.raises(ResearchExperimentConflict, match="receipt store"):
        verified_journal.transition(
            owner_id="owner-a", experiment_id=created.experiment_id,
            to_status="evaluated", evaluation_run_id=run.run_id,
            execution_receipt_id="unavailable-receipt",
        )


def test_evaluation_run_owner_and_candidate_benchmark_must_match(tmp_path):
    path = tmp_path / "experiments.sqlite3"
    store, wrong_owner_run = _evaluation_store(tmp_path, owner="owner-b", suffix="owner")
    candidate_registry = CandidateRegistry(tmp_path / "owner-candidates.sqlite3")
    candidate_registry.register_artifact(
        owner_id="owner-a", candidate_id="candidate-v1", artifact_type="prompt",
        artifact_bytes=b"candidate-v1",
    )
    journal = ResearchExperimentJournal(
        path, evaluation_run_store=store, candidate_registry=candidate_registry,
    )
    created = _create(journal)
    journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="queued")
    journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="running")
    with pytest.raises(KeyError):
        journal.transition(
            owner_id="owner-a", experiment_id=created.experiment_id,
            to_status="evaluated", evaluation_run_id=wrong_owner_run.run_id, execution_receipt_id="unavailable-receipt",
        )
    other_store, wrong_candidate_run = _evaluation_store(
        tmp_path, candidate="different-candidate", suffix="candidate",
    )
    journal.evaluation_run_store = other_store
    with pytest.raises(ResearchExperimentConflict):
        journal.transition(
            owner_id="owner-a", experiment_id=created.experiment_id,
            to_status="evaluated", evaluation_run_id=wrong_candidate_run.run_id, execution_receipt_id="unavailable-receipt",
        )

    digest_store, wrong_digest_run = _evaluation_store(
        tmp_path, candidate="candidate-v1", candidate_digest=_digest("different-bytes"),
        suffix="digest",
    )
    journal.evaluation_run_store = digest_store
    with pytest.raises(ResearchExperimentConflict, match="candidate"):
        journal.transition(
            owner_id="owner-a", experiment_id=created.experiment_id,
            to_status="evaluated", evaluation_run_id=wrong_digest_run.run_id, execution_receipt_id="unavailable-receipt",
        )


def test_candidate_parent_requires_paired_digest_and_no_self_parent(tmp_path):
    journal = ResearchExperimentJournal(tmp_path / "experiments.sqlite3")
    with pytest.raises(ValueError):
        journal.create(
            owner_id="owner-a", idempotency_key="request-1", hypothesis="h",
            objective="o", benchmark_id="bench", benchmark_version=1,
            benchmark_digest=_digest("bench"), baseline_candidate_id="base",
            candidate_id="candidate", candidate_digest=_digest("candidate"),
            parent_candidate_id="parent",
        )
    with pytest.raises(ValueError):
        journal.create(
            owner_id="owner-a", idempotency_key="request-2", hypothesis="h",
            objective="o", benchmark_id="bench", benchmark_version=1,
            benchmark_digest=_digest("bench"), baseline_candidate_id="base",
            candidate_id="candidate", candidate_digest=_digest("candidate"),
            parent_candidate_id="candidate", parent_candidate_digest=_digest("candidate"),
        )


def test_list_is_bounded_and_owner_filtered(tmp_path):
    journal = ResearchExperimentJournal(tmp_path / "experiments.sqlite3")
    _create(journal)
    _create(journal, key="request-2")
    assert len(journal.list(owner_id="owner-a", limit=1)) == 1
    with pytest.raises(ValueError):
        journal.list(owner_id="owner-a", limit=0)


def test_input_limits_and_digest_validation(tmp_path):
    journal = ResearchExperimentJournal(tmp_path / "experiments.sqlite3")
    with pytest.raises(ValueError):
        journal.create(
            owner_id="owner-a", idempotency_key="request-1", hypothesis=" ",
            objective="o", benchmark_id="bench", benchmark_version=1,
            benchmark_digest="bad", baseline_candidate_id="base",
            candidate_id="candidate", candidate_digest=_digest("candidate"),
        )


def test_rejection_preserves_associated_evaluation_run(tmp_path):
    store, run = _evaluation_store(tmp_path)
    journal = ResearchExperimentJournal(tmp_path / "experiments.sqlite3", evaluation_run_store=store)
    created = _create(journal)
    journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="queued")
    journal.transition(owner_id="owner-a", experiment_id=created.experiment_id, to_status="running")
    with pytest.raises(ValueError, match="execution_receipt_id"):
        journal.transition(
            owner_id="owner-a", experiment_id=created.experiment_id,
            to_status="evaluated", evaluation_run_id=run.run_id,
        )
    rejected = journal.transition(
        owner_id="owner-a", experiment_id=created.experiment_id,
        to_status="rejected", actor="reviewer", note="insufficient evidence",
    )
    assert rejected.evaluation_run_id is None
    assert rejected.execution_receipt_id is None


def test_experiment_creation_requires_registered_candidate_identity_when_registry_configured(tmp_path):
    digest = _digest("candidate-v1")
    registry = CandidateRegistry(tmp_path / "candidates.sqlite3")
    parent = registry.register_artifact(
        owner_id="owner-a", candidate_id="parent-v1", artifact_type="prompt",
        artifact_bytes=b"parent-v1",
    )
    candidate = registry.register_artifact(
        owner_id="owner-a", candidate_id="candidate-v1", artifact_type="prompt",
        artifact_bytes=b"candidate-v1", parent_candidate_id=parent.candidate_id,
        parent_content_digest=parent.content_digest,
    )
    journal = ResearchExperimentJournal(
        tmp_path / "experiments.sqlite3", candidate_registry=registry,
    )
    created = journal.create(
        owner_id="owner-a", idempotency_key="registered-candidate",
        hypothesis="h", objective="o", benchmark_id="assistant-quality",
        benchmark_version=1, benchmark_digest=_digest("benchmark-v1"),
        baseline_candidate_id="baseline-v1", candidate_id="candidate-v1",
        candidate_digest=digest, parent_candidate_id="parent-v1",
        parent_candidate_digest=parent.content_digest,
    )
    assert created.candidate_id == "candidate-v1"
    with pytest.raises(CandidateConflict):
        journal.create(
            owner_id="owner-a", idempotency_key="wrong-digest",
            hypothesis="h", objective="o", benchmark_id="assistant-quality",
            benchmark_version=1, benchmark_digest=_digest("benchmark-v1"),
            baseline_candidate_id="baseline-v1", candidate_id="candidate-v1",
            candidate_digest=_digest("tampered"),
            parent_candidate_id="parent-v1",
            parent_candidate_digest=parent.content_digest,
        )
