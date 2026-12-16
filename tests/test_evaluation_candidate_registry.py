import sqlite3
import tempfile
import unittest
from pathlib import Path

from evaluation.benchmark_registry import BenchmarkDefinition, BenchmarkRegistry
from evaluation.artifact_verifier import FileArtifactVerifier
from evaluation.candidate_registry import EvaluationCandidateRegistry
from evaluation.model_eval import EvalCase
from evaluation.run_store import EvaluationRunStore
from evaluation.service import (
    EvaluationService, RegisteredCandidateAdapterResolver, TrustedEvaluationAdapter,
)


class EvaluationCandidateRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "candidates.sqlite3"
        self.registry = EvaluationCandidateRegistry(self.path)
        self.digest = "a" * 64

    def tearDown(self):
        self.temp.cleanup()

    def _register(self, owner="owner-a", candidate="candidate-v1", **overrides):
        values = {
            "owner_id": owner,
            "candidate_id": candidate,
            "provider_id": "local-provider",
            "model_id": "model-7b-q4",
            "artifact_digest": self.digest,
        }
        values.update(overrides)
        return self.registry.register(**values)

    def test_registration_is_immutable_idempotent_and_restart_durable(self):
        first = self._register()
        repeated = self._register()
        self.assertEqual(first, repeated)
        reopened = EvaluationCandidateRegistry(self.path)
        self.assertEqual(reopened.get(owner_id="owner-a", candidate_id="candidate-v1"), first)
        with self.assertRaisesRegex(ValueError, "immutable"):
            self._register(model_id="different-model")

    def test_candidate_identity_is_owner_scoped(self):
        self._register()
        with self.assertRaises(KeyError):
            self.registry.get(owner_id="owner-b", candidate_id="candidate-v1")
        other = self._register(owner="owner-b")
        self.assertEqual(other.owner_id, "owner-b")

    def test_revocation_is_durable_and_cannot_be_reversed(self):
        self._register()
        revoked = self.registry.revoke(owner_id="owner-a", candidate_id="candidate-v1")
        self.assertEqual(revoked.state, "revoked")
        with self.assertRaises(KeyError):
            self.registry.get(owner_id="owner-a", candidate_id="candidate-v1")
        reopened = EvaluationCandidateRegistry(self.path)
        self.assertEqual(
            reopened.get(owner_id="owner-a", candidate_id="candidate-v1", include_revoked=True).state,
            "revoked",
        )
        with self.assertRaisesRegex(ValueError, "revoked"):
            self._register()

    def test_artifact_digest_and_candidate_id_are_validated(self):
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self._register(artifact_digest="not-a-digest")
        with self.assertRaisesRegex(ValueError, "identifier"):
            self._register(candidate="../model")

    def test_persisted_record_tampering_fails_closed(self):
        record = self._register()
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE evaluation_candidates SET model_id=? WHERE owner_id=? AND candidate_id=?",
                ("tampered", record.owner_id, record.candidate_id),
            )
        with self.assertRaisesRegex(RuntimeError, "integrity"):
            self.registry.get(owner_id="owner-a", candidate_id="candidate-v1")

    def test_adapter_resolver_binds_metadata_and_rejects_identity_mismatch(self):
        self._register()
        adapter = TrustedEvaluationAdapter(
            "local-provider", "model-7b-q4",
            lambda prompt, *, timeout_seconds: "bounded",
        )
        resolver = RegisteredCandidateAdapterResolver(
            self.registry, lambda candidate: adapter,
            lambda candidate: True,
        )
        self.assertIs(resolver("owner-a", "candidate-v1"), adapter)
        mismatch = RegisteredCandidateAdapterResolver(
            self.registry,
            lambda candidate: TrustedEvaluationAdapter(
                "cloud-provider", candidate.model_id,
                lambda prompt, *, timeout_seconds: "wrong",
            ),
            lambda candidate: True,
        )
        with self.assertRaisesRegex(ValueError, "identity"):
            mismatch("owner-a", "candidate-v1")

    def test_evaluation_service_executes_only_registry_bound_adapter(self):
        self._register()
        benchmark_registry = BenchmarkRegistry()
        benchmark = benchmark_registry.register(BenchmarkDefinition(
            "candidate-bound-smoke", 1, "Candidate-bound smoke",
            (EvalCase("case-1", "reasoning", "Explain retries", required_terms=("retry",)),),
        ))
        adapter = TrustedEvaluationAdapter(
            "local-provider", "model-7b-q4",
            lambda prompt, *, timeout_seconds: "A retry is bounded.",
        )
        resolver = RegisteredCandidateAdapterResolver(
            self.registry, lambda candidate: adapter,
            lambda candidate: True,
        )
        store = EvaluationRunStore(Path(self.temp.name) / "runs.sqlite3")
        service = EvaluationService(benchmark_registry, store, resolver)
        run = service.run(
            owner_id="owner-a", idempotency_key="candidate-bound-run",
            benchmark_id=benchmark.benchmark_id, benchmark_version=benchmark.version,
            benchmark_digest=benchmark.digest, candidate_id="candidate-v1",
        )
        self.assertEqual(run.provider_id, "local-provider")
        self.assertEqual(run.model_id, "model-7b-q4")
        self.assertEqual(run.candidate_id, "candidate-v1")
        self.assertEqual(run.report["passed_count"], 1)

    def test_adapter_resolver_uses_real_file_digest_verifier(self):
        artifact_root = Path(self.temp.name) / "artifacts"
        artifact_root.mkdir()
        artifact = artifact_root / "model.bin"
        artifact.write_bytes(b"trusted artifact bytes")
        import hashlib
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        self._register(artifact_digest=digest)
        verifier = FileArtifactVerifier(artifact_root, lambda candidate: "model.bin")
        adapter = TrustedEvaluationAdapter(
            "local-provider", "model-7b-q4",
            lambda prompt, *, timeout_seconds: "verified",
        )
        resolver = RegisteredCandidateAdapterResolver(
            self.registry, lambda candidate: adapter, verifier,
        )
        self.assertIs(resolver("owner-a", "candidate-v1"), adapter)
        artifact.write_bytes(b"replaced artifact bytes")
        with self.assertRaisesRegex(RuntimeError, "artifact verification"):
            resolver("owner-a", "candidate-v1")

    def test_adapter_resolver_fails_closed_when_artifact_is_not_verified(self):
        self._register()
        resolver = RegisteredCandidateAdapterResolver(
            self.registry,
            lambda candidate: self.fail("adapter must not be constructed"),
            lambda candidate: False,
        )
        with self.assertRaisesRegex(RuntimeError, "artifact verification"):
            resolver("owner-a", "candidate-v1")

    def test_adapter_resolver_cannot_use_revoked_or_other_owner_candidate(self):
        self._register()
        resolver = RegisteredCandidateAdapterResolver(
            self.registry,
            lambda candidate: TrustedEvaluationAdapter(
                candidate.provider_id, candidate.model_id,
                lambda prompt, *, timeout_seconds: "ok",
            ),
            lambda candidate: True,
        )
        with self.assertRaises(KeyError):
            resolver("owner-b", "candidate-v1")
        self.registry.revoke(owner_id="owner-a", candidate_id="candidate-v1")
        with self.assertRaises(KeyError):
            resolver("owner-a", "candidate-v1")


if __name__ == "__main__":
    unittest.main()
