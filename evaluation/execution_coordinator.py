"""Trusted control-plane coordination for research execution receipts.

This service issues run-bound challenges and completes experiments only after
the journal revalidates a signed, successful receipt. It does not start runners,
open network listeners, or execute candidate code.
"""
from __future__ import annotations

import hashlib

from evaluation.execution_receipt_store import ExecutionReceiptChallenge, ExecutionReceiptStore
from evaluation.research_experiments import (
    ResearchExperiment,
    ResearchExperimentConflict,
    ResearchExperimentJournal,
)
from evaluation.run_store import EvaluationRun, EvaluationRunStore


class ResearchExecutionCoordinator:
    """Owner-scoped challenge and completion boundary for a configured runner."""

    def __init__(
        self,
        *,
        journal: ResearchExperimentJournal,
        evaluation_runs: EvaluationRunStore,
        receipts: ExecutionReceiptStore,
    ) -> None:
        if not isinstance(journal, ResearchExperimentJournal):
            raise TypeError("research_experiment_journal_required")
        if not isinstance(evaluation_runs, EvaluationRunStore):
            raise TypeError("evaluation_run_store_required")
        if not isinstance(receipts, ExecutionReceiptStore):
            raise TypeError("execution_receipt_store_required")
        if journal.evaluation_run_store is not evaluation_runs:
            raise ValueError("coordinator_and_journal_must_share_evaluation_run_store")
        if journal.execution_receipt_store is not receipts:
            raise ValueError("coordinator_and_journal_must_share_receipt_store")
        if journal.candidate_registry is None:
            raise ValueError("immutable_candidate_registry_required")
        if not all((journal.trusted_runner_id, journal.trusted_runner_key_id,
                    journal.runner_config_digest, journal.manifest_digest)):
            raise ValueError("operator_pinned_runner_policy_required")
        self.journal = journal
        self.evaluation_runs = evaluation_runs
        self.receipts = receipts

    def _matching_records(
        self, *, owner_id: str, experiment_id: str, evaluation_run_id: str,
    ) -> tuple[ResearchExperiment, EvaluationRun]:
        experiment = self.journal.get(owner_id=owner_id, experiment_id=experiment_id)
        run = self.evaluation_runs.get(owner_id=owner_id, run_id=evaluation_run_id)
        if (
            experiment.status not in {"running", "evaluated"}
            or run.candidate_id != experiment.candidate_id
            or run.candidate_digest != experiment.candidate_digest
            or run.benchmark_id != experiment.benchmark_id
            or run.benchmark_version != experiment.benchmark_version
            or run.benchmark_digest != experiment.benchmark_digest
        ):
            raise ResearchExperimentConflict(
                "evaluation run is not bound to this running experiment"
            )
        try:
            artifact = self.journal.candidate_registry.get_artifact(
                owner_id=owner_id, candidate_id=experiment.candidate_id,
            )
        except (KeyError, RuntimeError, ValueError) as exc:
            raise ResearchExperimentConflict(
                "candidate artifact is missing or failed digest verification"
            ) from exc
        if hashlib.sha256(artifact).hexdigest() != experiment.candidate_digest:
            raise ResearchExperimentConflict("candidate artifact digest does not match experiment")
        return experiment, run

    def issue_challenge(
        self, *, owner_id: str, experiment_id: str, evaluation_run_id: str,
        ttl_seconds: int = 300, now_unix: int | None = None,
    ) -> ExecutionReceiptChallenge:
        """Issue a one-time challenge only for a verified owner-scoped run."""
        experiment, run = self._matching_records(
            owner_id=owner_id, experiment_id=experiment_id,
            evaluation_run_id=evaluation_run_id,
        )
        if experiment.status != "running":
            raise ResearchExperimentConflict("execution challenge requires a running experiment")
        return self.receipts.issue(
            owner_id=owner_id, experiment_id=experiment.experiment_id,
            evaluation_run_id=run.run_id,
            candidate_digest=experiment.candidate_digest,
            benchmark_digest=experiment.benchmark_digest,
            runner_config_digest=self.journal.runner_config_digest,
            manifest_digest=self.journal.manifest_digest,
            key_id=self.journal.trusted_runner_key_id,
            candidate_id=experiment.candidate_id,
            benchmark_id=experiment.benchmark_id,
            benchmark_version=experiment.benchmark_version,
            runner_id=self.journal.trusted_runner_id,
            ttl_seconds=ttl_seconds, now_unix=now_unix,
        )

    def complete(
        self, *, owner_id: str, experiment_id: str, evaluation_run_id: str,
        receipt_id: str,
    ) -> ResearchExperiment:
        """Complete only when the exact successful receipt is verified by the journal."""
        experiment, run = self._matching_records(
            owner_id=owner_id, experiment_id=experiment_id,
            evaluation_run_id=evaluation_run_id,
        )
        try:
            self.receipts.get_successful_receipt(
                owner_id=owner_id, experiment_id=experiment.experiment_id,
                evaluation_run_id=run.run_id, receipt_id=receipt_id,
                candidate_id=experiment.candidate_id,
                candidate_digest=experiment.candidate_digest,
                benchmark_id=experiment.benchmark_id,
                benchmark_version=experiment.benchmark_version,
                benchmark_digest=experiment.benchmark_digest,
                runner_id=self.journal.trusted_runner_id,
                key_id=self.journal.trusted_runner_key_id,
                runner_config_digest=self.journal.runner_config_digest,
                manifest_digest=self.journal.manifest_digest,
            )
        except (KeyError, ValueError, RuntimeError) as exc:
            raise ResearchExperimentConflict(
                "receipt does not match the configured experiment and evaluation run"
            ) from exc
        if experiment.status == "evaluated":
            if (experiment.evaluation_run_id, experiment.execution_receipt_id) == (run.run_id, receipt_id):
                return experiment
            raise ResearchExperimentConflict("experiment was evaluated with a different run or receipt")
        return self.journal.transition(
            owner_id=owner_id, experiment_id=experiment_id,
            to_status="evaluated", actor="system",
            note="Completed after exact signed execution receipt verification.",
            evaluation_run_id=run.run_id, execution_receipt_id=receipt_id,
        )
