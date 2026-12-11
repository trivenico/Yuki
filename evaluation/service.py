"""Trusted execution orchestration for registered model benchmarks.

Only server-configured adapters execute cases. Callers select an owner-scoped
candidate; they cannot submit an EvalReport or a provider callable.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import threading
import time
from typing import Any, Callable, Mapping

from evaluation.benchmark_registry import BenchmarkRegistry
from evaluation.model_eval import EvalReport, ModelEvaluator
from evaluation.run_store import EvaluationRun, EvaluationRunConflict, EvaluationRunStore
from evaluation.research_experiments import ResearchExperimentConflict, ResearchExperimentJournal


@dataclass(frozen=True, slots=True)
class TrustedEvaluationAdapter:
    """A server-constructed provider adapter with a real per-call timeout.

    generate_with_timeout must enforce the supplied deadline in the underlying
    transport/process. The evaluator cannot preempt a synchronous Python call.
    candidate_digest is a host-declared identity for the resolved immutable
    candidate; it is provenance metadata, not an execution attestation.
    """
    provider_id: str
    model_id: str
    generate_with_timeout: Callable[..., str]
    candidate_digest: str | None = None

    def __post_init__(self) -> None:
        for value, field, limit in (
            (self.provider_id, "provider_id", 100),
            (self.model_id, "model_id", 200),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
                raise ValueError(f"{field} must be non-empty bounded text")
        if not callable(self.generate_with_timeout):
            raise TypeError("generate_with_timeout must be callable")
        if self.candidate_digest is not None and (
            not isinstance(self.candidate_digest, str)
            or len(self.candidate_digest) != 64
            or any(char not in "0123456789abcdef" for char in self.candidate_digest)
        ):
            raise ValueError("candidate_digest must be a lowercase SHA-256 digest")


class EvaluationService:
    """Run a pinned benchmark using an owner-authorized, trusted model adapter."""

    def __init__(
        self,
        registry: BenchmarkRegistry,
        store: EvaluationRunStore,
        adapter_for_candidate: Callable[[str, str], TrustedEvaluationAdapter],
        *,
        evaluator: ModelEvaluator | None = None,
        environment: Mapping[str, str] | None = None,
        max_concurrent_runs: int = 2,
        experiment_journal: ResearchExperimentJournal | None = None,
    ) -> None:
        if not isinstance(registry, BenchmarkRegistry):
            raise TypeError("registry must be a BenchmarkRegistry")
        if not isinstance(store, EvaluationRunStore):
            raise TypeError("store must be an EvaluationRunStore")
        if not callable(adapter_for_candidate):
            raise TypeError("adapter_for_candidate must be callable")
        if evaluator is not None and not isinstance(evaluator, ModelEvaluator):
            raise TypeError("evaluator must be a ModelEvaluator")
        if type(max_concurrent_runs) is not int or not 1 <= max_concurrent_runs <= 32:
            raise ValueError("max_concurrent_runs must be between 1 and 32")
        if experiment_journal is not None and not isinstance(experiment_journal, ResearchExperimentJournal):
            raise TypeError("experiment_journal must be a ResearchExperimentJournal")
        if experiment_journal is not None and experiment_journal.evaluation_run_store is not store:
            raise ValueError("experiment journal must use this exact EvaluationRunStore instance")
        self.registry = registry
        self.store = store
        self.adapter_for_candidate = adapter_for_candidate
        self.evaluator = evaluator or ModelEvaluator()
        self.environment = dict(environment or {})
        self.experiment_journal = experiment_journal
        self._slots = threading.BoundedSemaphore(max_concurrent_runs)

    def run(
        self,
        *,
        owner_id: str,
        idempotency_key: str,
        benchmark_id: str,
        benchmark_version: int,
        benchmark_digest: str,
        candidate_id: str,
        experiment_id: str | None = None,
    ) -> EvaluationRun:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("owner_id must be non-empty bounded text")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
            raise ValueError("idempotency_key must be non-empty bounded text")
        if not isinstance(candidate_id, str) or not candidate_id.strip() or len(candidate_id) > 200:
            raise ValueError("candidate_id must be non-empty bounded text")
        if self.experiment_journal is None and experiment_id is not None:
            raise ValueError("experiment_id requires a configured experiment_journal")
        if self.experiment_journal is not None and (not isinstance(experiment_id, str) or not experiment_id.strip()):
            raise ValueError("experiment_id is required when an experiment_journal is configured")
        if not self._slots.acquire(blocking=False):
            raise EvaluationCapacityError("evaluation capacity is currently full")
        try:
            benchmark = self.registry.resolve(
                benchmark_id, benchmark_version, expected_digest=benchmark_digest,
            )
            if self.experiment_journal is not None:
                experiment = self.experiment_journal.get(
                    owner_id=owner_id, experiment_id=experiment_id,
                )
                if (
                    experiment.status not in {"running", "evaluated"}
                    or experiment.candidate_id != candidate_id
                    or experiment.benchmark_id != benchmark.benchmark_id
                    or experiment.benchmark_version != benchmark.version
                    or experiment.benchmark_digest != benchmark.digest
                ):
                    raise ResearchExperimentConflict(
                        "experiment must be running and match the requested candidate and benchmark"
                    )
            adapter = self.adapter_for_candidate(owner_id, candidate_id)
            if not isinstance(adapter, TrustedEvaluationAdapter):
                raise TypeError("candidate resolver must return a TrustedEvaluationAdapter")
            if self.experiment_journal is not None and adapter.candidate_digest is None:
                raise ResearchExperimentConflict("experiment evaluation requires a digest-bound candidate adapter")
            if self.experiment_journal is not None and adapter.candidate_digest != experiment.candidate_digest:
                raise ResearchExperimentConflict("candidate adapter digest does not match the registered experiment artifact")
            if self.experiment_journal is not None:
                candidate_registry = self.experiment_journal.candidate_registry
                if candidate_registry is None:
                    raise ResearchExperimentConflict("immutable candidate artifact registry is not configured")
                try:
                    candidate_bytes = candidate_registry.get_artifact(
                        owner_id=owner_id, candidate_id=candidate_id,
                    )
                except (KeyError, RuntimeError, ValueError) as exc:
                    raise ResearchExperimentConflict(
                        "experiment candidate artifact is missing or failed digest verification"
                    ) from exc
                candidate_bytes_digest = hashlib.sha256(candidate_bytes).hexdigest()
                if candidate_bytes_digest != experiment.candidate_digest:
                    raise ResearchExperimentConflict(
                        "stored candidate artifact bytes do not match the experiment digest"
                    )
            previous = self.store.get_by_idempotency(
                owner_id=owner_id, idempotency_key=idempotency_key,
            )
            if previous is not None:
                same_request = (
                    previous.benchmark_id == benchmark.benchmark_id
                    and previous.benchmark_version == benchmark.version
                    and previous.benchmark_digest == benchmark.digest
                    and previous.candidate_id == candidate_id
                    and previous.candidate_digest == adapter.candidate_digest
                    and previous.provider_id == adapter.provider_id
                    and previous.model_id == adapter.model_id
                    and previous.environment == self.environment
                )
                if not same_request:
                    raise EvaluationRunConflict(
                        "idempotency key was used for a different evaluation request"
                    )
                if self.experiment_journal is not None:
                    current_experiment = self.experiment_journal.get(
                        owner_id=owner_id, experiment_id=experiment_id,
                    )
                    if current_experiment.status == "evaluated":
                        if current_experiment.evaluation_run_id != previous.run_id:
                            raise ResearchExperimentConflict(
                                "evaluated experiment is linked to a different evaluation run"
                            )
                    else:
                        self.experiment_journal.transition(
                            owner_id=owner_id, experiment_id=experiment_id,
                            to_status="evaluated", actor="system",
                            evaluation_run_id=previous.run_id,
                        )
                return previous
            request_digest = self.store.request_digest_for(
                benchmark_id=benchmark.benchmark_id,
                benchmark_version=benchmark.version,
                benchmark_digest=benchmark.digest,
                candidate_id=candidate_id,
                provider_id=adapter.provider_id,
                model_id=adapter.model_id,
                environment=self.environment,
                candidate_digest=adapter.candidate_digest,
            )
            lease_token = self.store.acquire_claim(
                owner_id=owner_id,
                idempotency_key=idempotency_key,
                request_digest=request_digest,
            )
            if lease_token is None:
                completed = self.store.get_by_idempotency(
                    owner_id=owner_id, idempotency_key=idempotency_key,
                )
                if completed is None:
                    raise RuntimeError("completed evaluation disappeared after claim acquisition")
                return completed
            try:
                case_index = 0
                suite_started = time.monotonic()

                def generate(prompt: str) -> str:
                    nonlocal case_index
                    case = benchmark.cases[case_index]
                    case_index += 1
                    # Pass the remaining suite budget, not the original total
                    # budget, so later cases cannot each consume a fresh full
                    # deadline. The adapter must enforce this at the transport.
                    remaining = (
                        self.evaluator.max_total_duration_seconds
                        - (time.monotonic() - suite_started)
                    )
                    timeout_seconds = min(float(case.max_latency_seconds), remaining)
                    if timeout_seconds <= 0:
                        raise TimeoutError("evaluation suite deadline exhausted")
                    return adapter.generate_with_timeout(
                        prompt, timeout_seconds=timeout_seconds,
                    )

                report = self.evaluator.run(
                    candidate_id, generate, benchmark.cases, approval_required=True,
                )
                if not isinstance(report, EvalReport):
                    raise RuntimeError("evaluator returned an invalid report")
                recorded = self.store.record(
                    owner_id=owner_id,
                    idempotency_key=idempotency_key,
                    benchmark_id=benchmark.benchmark_id,
                    benchmark_version=benchmark.version,
                    benchmark_digest=benchmark.digest,
                    candidate_id=candidate_id,
                    provider_id=adapter.provider_id,
                    model_id=adapter.model_id,
                    environment=self.environment,
                    report=report,
                    lease_token=lease_token,
                    candidate_digest=adapter.candidate_digest,
                )
                if self.experiment_journal is not None:
                    self.experiment_journal.transition(
                        owner_id=owner_id, experiment_id=experiment_id,
                        to_status="evaluated", actor="system",
                        evaluation_run_id=recorded.run_id,
                    )
                return recorded
            finally:
                self.store.release_claim(
                    owner_id=owner_id,
                    idempotency_key=idempotency_key,
                    lease_token=lease_token,
                )
        finally:
            self._slots.release()


class EvaluationCapacityError(RuntimeError):
    """The configured number of concurrent benchmark runs is already active."""
