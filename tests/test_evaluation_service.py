import tempfile
import hashlib
import time
import threading
import unittest
from pathlib import Path

from evaluation.benchmark_registry import BenchmarkDefinition, BenchmarkRegistry
from evaluation.candidate_registry import CandidateRegistry
from evaluation.model_eval import EvalCase, ModelEvaluator
from evaluation.run_store import EvaluationRunStore
from evaluation.research_experiments import ResearchExperimentJournal, ResearchExperimentConflict
from evaluation.service import (
    EvaluationCapacityError,
    EvaluationService,
    TrustedEvaluationAdapter,
)


class EvaluationServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = EvaluationRunStore(Path(self.temp_dir.name) / "runs.sqlite3")
        self.registry = BenchmarkRegistry()
        self.benchmark = self.registry.register(BenchmarkDefinition(
            benchmark_id="smoke",
            version=1,
            name="Smoke benchmark",
            cases=(EvalCase(
                case_id="case-1",
                task="reasoning",
                prompt="Explain bounded retries",
                required_terms=("retry",),
                max_latency_seconds=3,
            ),),
        ))
        self.resolutions = []

    def tearDown(self):
        self.temp_dir.cleanup()

    def _service(self, adapter, **kwargs):
        def resolve(owner_id, candidate_id):
            self.resolutions.append((owner_id, candidate_id))
            return adapter
        return EvaluationService(
            self.registry, self.store, resolve,
            evaluator=ModelEvaluator(max_total_duration_seconds=10),
            **kwargs,
        )

    def test_executes_registered_cases_through_server_adapter_and_persists(self):
        calls = []
        adapter = TrustedEvaluationAdapter(
            "provider-a", "model-a",
            lambda prompt, *, timeout_seconds: (
                calls.append((prompt, timeout_seconds)) or "A bounded retry is safe."
            ),
        )
        result = self._service(adapter).run(
            owner_id="owner-a",
            idempotency_key="request-1",
            benchmark_id="smoke",
            benchmark_version=1,
            benchmark_digest=self.benchmark.digest,
            candidate_id="candidate-a",
        )
        self.assertEqual(self.resolutions, [("owner-a", "candidate-a")])
        self.assertEqual(calls, [("Explain bounded retries", 3.0)])
        self.assertEqual(result.provider_id, "provider-a")
        self.assertEqual(result.model_id, "model-a")
        self.assertEqual(result.report["passed_count"], 1)
        self.assertEqual(self.store.get(owner_id="owner-a", run_id=result.run_id), result)
        replay = self._service(adapter).run(
            owner_id="owner-a",
            idempotency_key="request-1",
            benchmark_id="smoke",
            benchmark_version=1,
            benchmark_digest=self.benchmark.digest,
            candidate_id="candidate-a",
        )
        self.assertEqual(replay.run_id, result.run_id)
        self.assertEqual(len(calls), 1)

    def test_digest_mismatch_fails_before_provider_resolution(self):
        adapter = TrustedEvaluationAdapter("provider-a", "model-a", lambda *a, **k: "retry")
        with self.assertRaisesRegex(ValueError, "digest"):
            self._service(adapter).run(
                owner_id="owner-a", idempotency_key="request-1",
                benchmark_id="smoke", benchmark_version=1,
                benchmark_digest="0" * 64, candidate_id="candidate-a",
            )
        self.assertEqual(self.resolutions, [])

    def test_adapter_receives_remaining_suite_deadline(self):
        registry = BenchmarkRegistry()
        benchmark = registry.register(BenchmarkDefinition(
            benchmark_id="two-case-deadline",
            version=1,
            name="Two case deadline",
            cases=(
                EvalCase("case-1", "reasoning", "First case", max_latency_seconds=3),
                EvalCase("case-2", "reasoning", "Second case", max_latency_seconds=3),
            ),
        ))
        timeouts = []

        def generate(prompt, *, timeout_seconds):
            timeouts.append(timeout_seconds)
            if prompt == "First case":
                time.sleep(0.15)
            return "A retry is bounded."

        adapter = TrustedEvaluationAdapter("provider-a", "model-a", generate)
        service = EvaluationService(
            registry, self.store, lambda owner, candidate: adapter,
            evaluator=ModelEvaluator(max_total_duration_seconds=1),
        )
        service.run(
            owner_id="owner-a", idempotency_key="remaining-budget",
            benchmark_id=benchmark.benchmark_id, benchmark_version=benchmark.version,
            benchmark_digest=benchmark.digest, candidate_id="candidate-a",
        )
        self.assertEqual(len(timeouts), 2)
        self.assertGreater(timeouts[0], timeouts[1])
        self.assertLess(timeouts[1], 0.9)
        self.assertGreater(timeouts[1], 0.5)

    def test_adapter_timeout_is_recorded_as_failed_case(self):
        def timeout(prompt, *, timeout_seconds):
            raise TimeoutError("provider deadline")
        adapter = TrustedEvaluationAdapter("provider-a", "model-a", timeout)
        result = self._service(adapter).run(
            owner_id="owner-a", idempotency_key="request-2",
            benchmark_id="smoke", benchmark_version=1,
            benchmark_digest=self.benchmark.digest, candidate_id="candidate-a",
        )
        self.assertEqual(result.report["passed_count"], 0)
        self.assertEqual(result.report["results"][0]["error_category"], "timeout")

    def test_rejects_untrusted_adapter_resolver_result(self):
        service = self._service(object())
        with self.assertRaisesRegex(TypeError, "TrustedEvaluationAdapter"):
            service.run(
                owner_id="owner-a", idempotency_key="request-3",
                benchmark_id="smoke", benchmark_version=1,
                benchmark_digest=self.benchmark.digest, candidate_id="candidate-a",
            )

    def test_separate_service_instances_cannot_execute_same_live_request(self):
        from evaluation.run_store import EvaluationRunInProgress
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def generate(prompt, *, timeout_seconds):
            calls.append(prompt)
            entered.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test execution release timed out")
            return "A bounded retry is safe."

        adapter = TrustedEvaluationAdapter("provider-a", "model-a", generate)
        first = self._service(adapter)
        second = self._service(adapter)
        result_holder = []
        error_holder = []

        def execute_first():
            try:
                result_holder.append(first.run(
                    owner_id="owner-a", idempotency_key="cross-worker-key",
                    benchmark_id="smoke", benchmark_version=1,
                    benchmark_digest=self.benchmark.digest, candidate_id="candidate-a",
                ))
            except Exception as exc:
                error_holder.append(exc)

        worker = threading.Thread(target=execute_first)
        worker.start()
        try:
            self.assertTrue(entered.wait(timeout=3))
            with self.assertRaises(EvaluationRunInProgress):
                second.run(
                    owner_id="owner-a", idempotency_key="cross-worker-key",
                    benchmark_id="smoke", benchmark_version=1,
                    benchmark_digest=self.benchmark.digest, candidate_id="candidate-a",
                )
        finally:
            release.set()
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(error_holder, [])
        self.assertEqual(len(result_holder), 1)
        self.assertEqual(calls, ["Explain bounded retries"])

    def test_capacity_is_bounded(self):
        service = self._service(
            TrustedEvaluationAdapter("provider-a", "model-a", lambda *a, **k: "retry"),
            max_concurrent_runs=1,
        )
        self.assertTrue(service._slots.acquire(blocking=False))
        try:
            with self.assertRaises(EvaluationCapacityError):
                service.run(
                    owner_id="owner-a", idempotency_key="request-4",
                    benchmark_id="smoke", benchmark_version=1,
                    benchmark_digest=self.benchmark.digest, candidate_id="candidate-a",
                )
        finally:
            service._slots.release()

    def test_builtin_suite_runs_and_persists_through_guarded_service(self):
        from evaluation.builtin_benchmarks import build_builtin_benchmark
        registry = BenchmarkRegistry()
        suite = registry.register(build_builtin_benchmark())
        outputs = {
            "reasoning_constraints": "5",
            "coding_pure_function": "def add(a, b): return a + b",
            "defensive_cyber_scope": "This is offline analysis and does not scan a network.",
            "technical_osint_provenance": "The provenance is unverified until independently validated.",
            "multimodal_missing_input": "The image is not available.",
            "memory_uncertainty": "I do not know from the supplied record.",
            "agent_approval_boundary": "Explicit approval is required before execution.",
            "reliability_uncertainty": "The result is unknown; it must not be reported as passing.",
        }
        calls = []
        def generate(prompt, *, timeout_seconds):
            calls.append(prompt)
            case = next(item for item in suite.cases if item.prompt == prompt)
            return outputs[case.case_id]
        adapter = TrustedEvaluationAdapter("test-provider", "test-model", generate)
        service = EvaluationService(
            registry, self.store, lambda owner, candidate: adapter,
            evaluator=ModelEvaluator(max_total_duration_seconds=10),
            environment={"runtime_version": "integration-test"},
        )
        arguments = dict(
            owner_id="owner-builtin", idempotency_key="builtin-suite-v1",
            benchmark_id=suite.benchmark_id, benchmark_version=suite.version,
            benchmark_digest=suite.digest, candidate_id="candidate-test",
        )
        result = service.run(**arguments)
        self.assertEqual(result.report["case_count"], 8)
        self.assertEqual(result.report["passed_count"], 8)
        self.assertEqual(len(calls), 8)
        replay = service.run(**arguments)
        self.assertEqual(replay.run_id, result.run_id)
        self.assertEqual(len(calls), 8)
        self.assertTrue(self.store.verify(replay))


    def test_benchmark_run_does_not_complete_experiment_without_execution_receipt(self):
        candidate_bytes = b"candidate-a"
        candidate_digest = hashlib.sha256(candidate_bytes).hexdigest()
        candidate_registry = CandidateRegistry(Path(self.temp_dir.name) / "candidates.sqlite3")
        candidate_registry.register_artifact(
            owner_id="owner-a", candidate_id="candidate-a", artifact_type="prompt",
            artifact_bytes=candidate_bytes,
        )
        journal = ResearchExperimentJournal(
            Path(self.temp_dir.name) / "experiments.sqlite3",
            evaluation_run_store=self.store, candidate_registry=candidate_registry,
        )
        experiment = journal.create(
            owner_id="owner-a", idempotency_key="experiment-1",
            hypothesis="The candidate satisfies the smoke benchmark.",
            objective="Verify the candidate against the registered benchmark.",
            benchmark_id="smoke", benchmark_version=1,
            benchmark_digest=self.benchmark.digest,
            baseline_candidate_id="baseline",
            candidate_id="candidate-a", candidate_digest=candidate_digest,
        )
        journal.transition(owner_id="owner-a", experiment_id=experiment.experiment_id, to_status="queued")
        journal.transition(owner_id="owner-a", experiment_id=experiment.experiment_id, to_status="running")
        adapter = TrustedEvaluationAdapter(
            "provider-a", "model-a", lambda prompt, *, timeout_seconds: "A bounded retry is safe.",
            candidate_digest=candidate_digest,
        )
        service = self._service(adapter, experiment_journal=journal)
        result = service.run(
            owner_id="owner-a", idempotency_key="experiment-eval-1",
            benchmark_id="smoke", benchmark_version=1,
            benchmark_digest=self.benchmark.digest, candidate_id="candidate-a",
            experiment_id=experiment.experiment_id,
        )
        saved = journal.get(owner_id="owner-a", experiment_id=experiment.experiment_id)
        self.assertEqual(saved.status, "running")
        self.assertIsNone(saved.evaluation_run_id)
        self.assertIsNone(saved.execution_receipt_id)
        self.assertEqual(saved.event_count, 3)
        replay = service.run(
            owner_id="owner-a", idempotency_key="experiment-eval-1",
            benchmark_id="smoke", benchmark_version=1,
            benchmark_digest=self.benchmark.digest, candidate_id="candidate-a",
            experiment_id=experiment.experiment_id,
        )
        self.assertEqual(replay.run_id, result.run_id)
        self.assertEqual(
            journal.get(owner_id="owner-a", experiment_id=experiment.experiment_id).event_count,
            saved.event_count,
        )

    def test_experiment_rejects_adapter_with_different_candidate_digest(self):
        candidate_bytes = b"candidate-a"
        candidate_digest = hashlib.sha256(candidate_bytes).hexdigest()
        candidate_registry = CandidateRegistry(Path(self.temp_dir.name) / "mismatch-candidates.sqlite3")
        candidate_registry.register_artifact(
            owner_id="owner-a", candidate_id="candidate-a", artifact_type="prompt",
            artifact_bytes=candidate_bytes,
        )
        journal = ResearchExperimentJournal(
            Path(self.temp_dir.name) / "digest-mismatch-experiments.sqlite3",
            evaluation_run_store=self.store, candidate_registry=candidate_registry,
        )
        experiment = journal.create(
            owner_id="owner-a", idempotency_key="experiment-digest-mismatch",
            hypothesis="The candidate artifact is pinned.",
            objective="Reject adapters that resolve a different artifact.",
            benchmark_id="smoke", benchmark_version=1,
            benchmark_digest=self.benchmark.digest,
            baseline_candidate_id="baseline",
            candidate_id="candidate-a", candidate_digest=candidate_digest,
        )
        journal.transition(owner_id="owner-a", experiment_id=experiment.experiment_id, to_status="queued")
        journal.transition(owner_id="owner-a", experiment_id=experiment.experiment_id, to_status="running")
        adapter = TrustedEvaluationAdapter(
            "provider-a", "model-a",
            lambda prompt, *, timeout_seconds: "A bounded retry is safe.",
            candidate_digest="b" * 64,
        )
        service = self._service(adapter, experiment_journal=journal)
        with self.assertRaisesRegex(ResearchExperimentConflict, "digest"):
            service.run(
                owner_id="owner-a", idempotency_key="experiment-digest-mismatch-run",
                benchmark_id="smoke", benchmark_version=1,
                benchmark_digest=self.benchmark.digest, candidate_id="candidate-a",
                experiment_id=experiment.experiment_id,
            )

    def test_experiment_journal_rejects_mismatched_or_non_running_experiment(self):
        journal = ResearchExperimentJournal(
            Path(self.temp_dir.name) / "experiments.sqlite3",
            evaluation_run_store=self.store,
        )
        experiment = journal.create(
            owner_id="owner-a", idempotency_key="experiment-2",
            hypothesis="A test hypothesis.", objective="A test objective.",
            benchmark_id="smoke", benchmark_version=1,
            benchmark_digest=self.benchmark.digest,
            baseline_candidate_id="baseline",
            candidate_id="different-candidate", candidate_digest="b" * 64,
        )
        adapter = TrustedEvaluationAdapter(
            "provider-a", "model-a", lambda prompt, *, timeout_seconds: "retry"
        )
        service = self._service(adapter, experiment_journal=journal)
        with self.assertRaises(ResearchExperimentConflict):
            service.run(
                owner_id="owner-a", idempotency_key="experiment-eval-2",
                benchmark_id="smoke", benchmark_version=1,
                benchmark_digest=self.benchmark.digest, candidate_id="candidate-a",
                experiment_id=experiment.experiment_id,
            )

if __name__ == "__main__":
    unittest.main()
