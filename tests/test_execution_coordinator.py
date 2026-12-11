from __future__ import annotations

import hashlib
import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from evaluation.candidate_registry import CandidateRegistry
from evaluation.execution_coordinator import ResearchExecutionCoordinator
from evaluation.execution_receipt_store import ExecutionReceiptStore
from evaluation.model_eval import EvalCase, ModelEvaluator
from evaluation.research_experiments import ResearchExperimentConflict, ResearchExperimentJournal
from evaluation.run_store import EvaluationRunStore


def _digest(value: bytes | str) -> str:
    if isinstance(value, str):
        value = value.encode()
    return hashlib.sha256(value).hexdigest()


def _system(tmp_path):
    owner = "owner-a"
    candidate_bytes = b"candidate source bytes"
    candidate_digest = _digest(candidate_bytes)
    benchmark_digest = _digest("benchmark-v1")
    runs = EvaluationRunStore(tmp_path / "runs.sqlite3")
    report = ModelEvaluator().run(
        "candidate-v1", lambda prompt: "bounded evaluation output",
        [EvalCase("case-1", "reasoning", "Evaluate.")],
    )
    run = runs.record(
        owner_id=owner, idempotency_key="eval-1",
        benchmark_id="benchmark-1", benchmark_version=1,
        benchmark_digest=benchmark_digest, candidate_id="candidate-v1",
        candidate_digest=candidate_digest, provider_id="local", model_id="test",
        environment={"platform": "test"}, report=report,
    )
    candidates = CandidateRegistry(tmp_path / "candidates.sqlite3")
    candidates.register_artifact(
        owner_id=owner, candidate_id="candidate-v1",
        artifact_type="source", artifact_bytes=candidate_bytes,
    )
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )
    receipts = ExecutionReceiptStore(
        tmp_path / "receipts.sqlite3", trusted_runner_keys={"runner-key": public},
    )
    config_digest = _digest("runner-config")
    manifest_digest = _digest("manifest")
    journal = ResearchExperimentJournal(
        tmp_path / "experiments.sqlite3", evaluation_run_store=runs,
        candidate_registry=candidates, execution_receipt_store=receipts,
        trusted_runner_id="runner-1", trusted_runner_key_id="runner-key",
        runner_config_digest=config_digest, manifest_digest=manifest_digest,
    )
    experiment = journal.create(
        owner_id=owner, idempotency_key="experiment-1",
        hypothesis="Test hypothesis", objective="Test objective",
        benchmark_id="benchmark-1", benchmark_version=1,
        benchmark_digest=benchmark_digest, baseline_candidate_id="baseline",
        candidate_id="candidate-v1", candidate_digest=candidate_digest,
    )
    journal.transition(owner_id=owner, experiment_id=experiment.experiment_id, to_status="queued")
    journal.transition(owner_id=owner, experiment_id=experiment.experiment_id, to_status="running")
    coordinator = ResearchExecutionCoordinator(
        journal=journal, evaluation_runs=runs, receipts=receipts,
    )
    return owner, run, experiment, coordinator, receipts, private, config_digest, manifest_digest


def test_challenge_is_issued_only_for_matching_owner_run_and_running_experiment(tmp_path):
    owner, run, experiment, coordinator, *_ = _system(tmp_path)
    challenge = coordinator.issue_challenge(
        owner_id=owner, experiment_id=experiment.experiment_id,
        evaluation_run_id=run.run_id, now_unix=int(time.time()),
    )
    assert challenge.owner_id == owner
    assert challenge.experiment_id == experiment.experiment_id
    assert challenge.evaluation_run_id == run.run_id
    with pytest.raises(KeyError):
        coordinator.issue_challenge(
            owner_id="another-owner", experiment_id=experiment.experiment_id,
            evaluation_run_id=run.run_id,
        )
    with pytest.raises(ResearchExperimentConflict, match="not bound"):
        coordinator.issue_challenge(
            owner_id=owner, experiment_id=experiment.experiment_id,
            evaluation_run_id="another-run",
        )


def test_completion_requires_exact_signed_receipt_and_is_idempotent(tmp_path):
    owner, run, experiment, coordinator, receipts, private, config_digest, manifest_digest = _system(tmp_path)
    now = int(time.time())
    challenge = coordinator.issue_challenge(
        owner_id=owner, experiment_id=experiment.experiment_id,
        evaluation_run_id=run.run_id, now_unix=now - 2,
    )
    claims = {
        "schema_version": 2, "key_id": "runner-key", "nonce": challenge.nonce,
        "owner_id": owner, "experiment_id": experiment.experiment_id,
        "evaluation_run_id": run.run_id, "candidate_id": experiment.candidate_id,
        "candidate_digest": experiment.candidate_digest,
        "benchmark_id": experiment.benchmark_id, "benchmark_version": experiment.benchmark_version,
        "benchmark_digest": experiment.benchmark_digest, "runner_id": "runner-1",
        "runner_version": "1.0", "runner_config_digest": config_digest,
        "manifest_digest": manifest_digest, "runtime_instance_id": "runtime-1",
        "status": "succeeded", "started_at_unix": now - 2,
        "completed_at_unix": now - 1, "output_digest": _digest("output"),
        "metrics_digest": _digest("metrics"),
    }
    payload = json.dumps(claims, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    receipt = receipts.verify_and_record(
        payload=payload, signature=private.sign(payload),
        expected_key_id="runner-key", expected_nonce=challenge.nonce,
        expected_owner_id=owner, expected_experiment_id=experiment.experiment_id,
        expected_evaluation_run_id=run.run_id, expected_candidate_id=experiment.candidate_id,
        expected_candidate_digest=experiment.candidate_digest,
        expected_benchmark_id=experiment.benchmark_id,
        expected_benchmark_version=experiment.benchmark_version,
        expected_benchmark_digest=experiment.benchmark_digest,
        expected_runner_id="runner-1", expected_runner_config_digest=config_digest,
        expected_manifest_digest=manifest_digest, now_unix=now,
    )
    completed = coordinator.complete(
        owner_id=owner, experiment_id=experiment.experiment_id,
        evaluation_run_id=run.run_id, receipt_id=receipt.receipt_id,
    )
    assert completed.status == "evaluated"
    assert completed.evaluation_run_id == run.run_id
    assert completed.execution_receipt_id == receipt.receipt_id
    assert coordinator.complete(
        owner_id=owner, experiment_id=experiment.experiment_id,
        evaluation_run_id=run.run_id, receipt_id=receipt.receipt_id,
    ) == completed
    with pytest.raises(ResearchExperimentConflict, match="different run or receipt"):
        coordinator.complete(
            owner_id=owner, experiment_id=experiment.experiment_id,
            evaluation_run_id=run.run_id, receipt_id="different-receipt",
        )
