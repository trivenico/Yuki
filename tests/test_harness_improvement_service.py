import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

from evaluation.evolution_candidates import EvolutionCandidateRegistry
from evaluation.harness_component_store import HarnessComponentStore
from evaluation.harness_improvement_service import HarnessImprovementService


@dataclass(frozen=True)
class FakeRun:
    owner_id: str
    run_id: str
    candidate_id: str
    candidate_digest: str
    record_digest: str
    report_digest: str
    benchmark_id: str = "harness-smoke"
    benchmark_version: int = 1
    benchmark_digest: str = "b" * 64
    execution_attempt_id: str = ""
    execution_manifest_digest: str = ""
    execution_artifact_digest: str = ""
    execution_receipt_digest: str = ""


class FakeRunStore:
    def __init__(self, run):
        self.run = run

    def get(self, *, owner_id, run_id):
        if owner_id != self.run.owner_id or run_id != self.run.run_id:
            raise KeyError("run not found")
        return self.run

    def verify(self, run):
        return run == self.run


class HarnessImprovementServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.candidates = EvolutionCandidateRegistry(root / "candidates.db")
        self.components = HarnessComponentStore(root / "components.db")
        self.service = HarnessImprovementService(
            root / "promotions.db",
            candidate_registry=self.candidates,
            component_store=self.components,
            authorize_owner=lambda owner, action: owner == "owner-a",
            authorize_reviewer=lambda owner, reviewer: owner == "owner-a" and reviewer == "reviewer-a",
            evaluation_gate=lambda candidate, artifact, run: True,
        )

    def _propose_reviewed(self):
        candidate, artifact = self.service.propose_component(
            owner_id="owner-a",
            component_name="tool_guidance",
            version="v1",
            content="Use only approved tools and cite evidence.",
            title="Safer tool guidance",
            rationale="Reduce unsupported tool use.",
            expected_outcome="Fewer out-of-scope tool attempts.",
        )
        reviewed = self.service.review_candidate(
            owner_id="owner-a", reviewer_id="reviewer-a",
            candidate_id=candidate.candidate_id,
            expected_digest=candidate.payload_digest,
            expected_revision=0, decision="accepted_for_evaluation",
            note="Approved for isolated evaluation.",
        )
        return reviewed, artifact

    def _attach_evidence(self, candidate):
        run = FakeRun(
            owner_id="owner-a", run_id="run-1",
            candidate_id=candidate.candidate_id,
            candidate_digest=candidate.payload_digest,
            record_digest="a" * 64, report_digest="c" * 64,
        )
        store = FakeRunStore(run)
        self.candidates.attach_evaluation(
            owner_id="owner-a", candidate_id=candidate.candidate_id,
            expected_digest=candidate.payload_digest, run_id=run.run_id,
            run_store=store,
        )
        return store

    def test_promotes_only_reviewed_candidate_with_verified_evaluation(self):
        candidate, artifact = self._propose_reviewed()
        run_store = self._attach_evidence(candidate)
        promoted = self.service.promote(
            owner_id="owner-a", candidate_id=candidate.candidate_id,
            expected_digest=candidate.payload_digest, run_id="run-1",
            run_store=run_store,
        )
        self.assertEqual(promoted.component_digest, artifact.digest)
        self.assertEqual(promoted.evaluation_record_digest, "a" * 64)
        available = self.service.list_promoted(owner_id="owner-a", run_store=run_store)
        self.assertEqual(len(available), 1)
        self.assertEqual(available[0][1], artifact)

    def test_unreviewed_candidate_cannot_be_promoted(self):
        candidate, _ = self.service.propose_component(
            owner_id="owner-a", component_name="skills", version="v1",
            content="A bounded skill.", title="Skill", rationale="Test.",
            expected_outcome="Improve task completion.",
        )
        with self.assertRaisesRegex(ValueError, "accepted_for_evaluation"):
            self.service.promote(
                owner_id="owner-a", candidate_id=candidate.candidate_id,
                expected_digest=candidate.payload_digest, run_id="run-1",
                run_store=FakeRunStore(None),
            )

    def test_missing_evaluation_link_blocks_promotion(self):
        candidate, _ = self._propose_reviewed()
        run = FakeRun(
            owner_id="owner-a", run_id="run-1",
            candidate_id=candidate.candidate_id,
            candidate_digest=candidate.payload_digest,
            record_digest="a" * 64, report_digest="c" * 64,
        )
        with self.assertRaisesRegex(ValueError, "no verified link"):
            self.service.promote(
                owner_id="owner-a", candidate_id=candidate.candidate_id,
                expected_digest=candidate.payload_digest, run_id="run-1",
                run_store=FakeRunStore(run),
            )

    def test_owner_and_reviewer_authorization_fail_closed(self):
        with self.assertRaises(PermissionError):
            self.service.propose_component(
                owner_id="owner-b", component_name="skills", version="v1",
                content="Skill.", title="Skill", rationale="Test.",
                expected_outcome="Outcome.",
            )
        candidate, _ = self.service.propose_component(
            owner_id="owner-a", component_name="skills", version="v1",
            content="Skill.", title="Skill", rationale="Test.",
            expected_outcome="Outcome.",
        )
        with self.assertRaises(PermissionError):
            self.service.review_candidate(
                owner_id="owner-a", reviewer_id="intruder",
                candidate_id=candidate.candidate_id,
                expected_digest=candidate.payload_digest,
                expected_revision=0, decision="accepted_for_evaluation",
            )

    def test_protected_component_cannot_be_proposed(self):
        with self.assertRaises(ValueError):
            self.service.propose_component(
                owner_id="owner-a", component_name="permissions", version="v1",
                content="Grant elevated access.", title="Policy", rationale="Test.",
                expected_outcome="Outcome.",
            )

    def test_evaluation_policy_must_return_literal_true(self):
        candidate, _ = self._propose_reviewed()
        run_store = self._attach_evidence(candidate)
        self.service.evaluation_gate = lambda candidate, artifact, run: 1
        with self.assertRaisesRegex(ValueError, "promotion policy"):
            self.service.promote(
                owner_id="owner-a", candidate_id=candidate.candidate_id,
                expected_digest=candidate.payload_digest, run_id="run-1",
                run_store=run_store,
            )


if __name__ == "__main__":
    unittest.main()
