"""Tests for human-gated evolution candidate lifecycle."""
import unittest

from automation.evolution_manager import (
    EvolutionCandidate, EvolutionGateError, activate, approve, propose,
    record_validation, reject, rollback, stage,
)


class EvolutionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.artifact = "a" * 64
        self.tests = "b" * 64
        self.evaluation = "c" * 64

    def validated(self, kind="skill"):
        candidate = propose(
            candidate_id="candidate-001", kind=kind,
            artifact_digest=self.artifact,
        )
        return record_validation(
            candidate, tests_passed=True, test_digest=self.tests,
            evaluation_passed=True, evaluation_digest=self.evaluation,
        )

    def test_requires_tests_evaluation_approval_and_rollback_before_activation(self):
        candidate = self.validated("model")
        with self.assertRaises(EvolutionGateError):
            stage(candidate, staged_ref="candidate-v2", rollback_ref="model-v1")
        candidate = approve(candidate, actor_id="owner")
        candidate = stage(candidate, staged_ref="candidate-v2", rollback_ref="model-v1")
        active = activate(candidate, operator_id="owner")
        self.assertEqual(active.status, "active")
        self.assertEqual(rollback(active, operator_id="owner").status, "rolled_back")

    def test_failed_tests_or_evaluation_block_validation(self):
        candidate = propose(
            candidate_id="candidate-002", kind="code",
            artifact_digest=self.artifact,
        )
        with self.assertRaises(EvolutionGateError):
            record_validation(
                candidate, tests_passed=False, test_digest=self.tests,
                evaluation_passed=True, evaluation_digest=self.evaluation,
            )
        with self.assertRaises(EvolutionGateError):
            record_validation(
                candidate, tests_passed=True, test_digest=self.tests,
                evaluation_passed=False, evaluation_digest=self.evaluation,
            )

    def test_candidate_cannot_self_approve_or_skip_staging(self):
        candidate = self.validated()
        with self.assertRaises(EvolutionGateError):
            activate(candidate, operator_id="owner")
        with self.assertRaises(EvolutionGateError):
            approve(candidate, actor_id="")

    def test_rejection_is_terminal(self):
        candidate = reject(self.validated(), reason="Regression in held-out evaluation")
        self.assertEqual(candidate.status, "rejected")
        with self.assertRaises(EvolutionGateError):
            approve(candidate, actor_id="owner")

    def test_forged_candidate_cannot_skip_evidence(self):
        forged = EvolutionCandidate(
            candidate_id="candidate-forged", kind="model",
            artifact_digest=self.artifact, status="approved",
            approved_by="model-generated",
        )
        with self.assertRaises(EvolutionGateError):
            stage(forged, staged_ref="v2", rollback_ref="v1")

    def test_invalid_digests_and_identical_stage_rollback_refs_are_rejected(self):
        with self.assertRaises(EvolutionGateError):
            propose(candidate_id="bad", kind="model", artifact_digest="not-a-digest")
        candidate = approve(self.validated(), actor_id="owner")
        with self.assertRaises(EvolutionGateError):
            stage(candidate, staged_ref="v1", rollback_ref="v1")


if __name__ == "__main__":
    unittest.main()
