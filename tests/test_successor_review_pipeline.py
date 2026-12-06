"""Tests for the explicit successor-review lifecycle orchestration boundary."""
from types import SimpleNamespace
import unittest

from automation.successor_review_pipeline import (
    SuccessorReviewPipeline, SuccessorReviewPipelineError,
)


class Store:
    def __init__(self, proposal=None, decision=None):
        self.proposal = proposal
        self.decision = decision
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(("create", kwargs))
        return self.proposal

    def approve(self, **kwargs):
        self.calls.append(("approve", kwargs))
        return self.proposal

    def get(self, **kwargs):
        self.calls.append(("get_proposal", kwargs))
        return self.proposal

    def materialize(self, **kwargs):
        self.calls.append(("materialize", kwargs))
        return "review-task"

    def get_task_id_for_review(self, **kwargs):
        self.calls.append(("get_task_id_for_review", kwargs))
        return "review-task"

    def record(self, **kwargs):
        self.calls.append(("record", kwargs))
        return self.decision

    def get_decision(self, **kwargs):
        self.calls.append(("get_decision", kwargs))
        return self.decision


class DecisionStore(Store):
    get = Store.get_decision


class SuccessorReviewPipelineTests(unittest.TestCase):
    def setUp(self):
        self.proposal = SimpleNamespace(
            successor_review_id="review-1", owner_id="owner-1",
            status="approved_pending_task", mission_id="mission-1", mission_version=7, reviewer_agent_id="reviewer-1",
            plan_id="plan-1", subtask_id="subtask-1",
            executor_agent_id="executor-1", supersedes_review_id="prior-review",
            supersedes_decision_digest="a" * 64, manifest_digest="b" * 64,
        )
        self.proposals = Store(proposal=self.proposal)
        self.materializer = Store()
        self.decisions = DecisionStore(decision=None)
        self.reconciled = []
        self.decision = SimpleNamespace(
            owner_id="owner-1", review_id="review-1",
            reviewer_agent_id="reviewer-1", reviewer_task_id="review-task",
            plan_id="plan-1", subtask_id="subtask-1",
            executor_agent_id="executor-1", supersedes_review_id="prior-review",
            supersedes_decision_digest="a" * 64, manifest_digest="b" * 64,
            outcome="verified", decision_digest="d" * 64,
        )
        self.decisions.decision = self.decision
        self.pipeline = SuccessorReviewPipeline(
            self.proposals, self.materializer, self.decisions,
            lambda owner, proposal, decision: True,
            reconcile_verified=self._reconcile,
        )

    def _reconcile(self, **kwargs):\n        self.reconciled.append(kwargs)\n        return MissionReconciliationReceipt(\n            mission_id=kwargs[\"mission_id\"],\n            expected_version=kwargs[\"expected_version\"],\n            new_version=kwargs[\"expected_version\"] + 1,\n            idempotency_key=kwargs[\"idempotency_key\"], applied=True,\n        )\n\n    def test_verified_decision_is_reconciled_only_after_evidence_verification(self):
        result = self.pipeline.verify_and_reconcile(owner_id="owner-1", review_id="review-1")
        self.assertTrue(result["reconciled"])
        self.assertIsInstance(result["reconciliation"], MissionReconciliationReceipt)\n        self.assertEqual(self.reconciled[0][\"expected_version\"], 7)
        self.assertEqual(len(self.reconciled), 1)

    def test_decision_from_different_reviewer_task_is_rejected(self):
        self.decision.reviewer_task_id = "other-task"
        with self.assertRaises(SuccessorReviewPipelineError):
            self.pipeline.verify_and_reconcile(owner_id="owner-1", review_id="review-1")
        self.assertEqual(self.reconciled, [])

    def test_unapproved_proposal_is_rejected_before_verification(self):
        self.proposal.status = "pending_approval"
        with self.assertRaises(SuccessorReviewPipelineError):
            self.pipeline.verify_and_reconcile(owner_id="owner-1", review_id="review-1")
        self.assertEqual(self.reconciled, [])

    def test_failed_or_inconclusive_decision_never_marks_mission_verified(self):
        self.decision.outcome = "inconclusive"
        result = self.pipeline.verify_and_reconcile(owner_id="owner-1", review_id="review-1")
        self.assertFalse(result["reconciled"])
        self.assertEqual(self.reconciled, [])

    def test_evidence_verifier_must_return_explicit_true(self):
        pipeline = SuccessorReviewPipeline(
            self.proposals, self.materializer, self.decisions,
            lambda owner, proposal, decision: 1,
            reconcile_verified=lambda **kwargs: self.fail("must not reconcile"),
        )
        with self.assertRaises(SuccessorReviewPipelineError):
            pipeline.verify_and_reconcile(owner_id="owner-1", review_id="review-1")

    def test_verifier_exception_fails_closed(self):
        def unavailable(*args):
            raise OSError("evidence store unavailable")
        pipeline = SuccessorReviewPipeline(
            self.proposals, self.materializer, self.decisions, unavailable,
            reconcile_verified=lambda **kwargs: self.fail("must not reconcile"),
        )
        with self.assertRaises(SuccessorReviewPipelineError):
            pipeline.verify_and_reconcile(owner_id="owner-1", review_id="review-1")

    def test_reconciliation_failure_does_not_claim_success(self):
        pipeline = SuccessorReviewPipeline(
            self.proposals, self.materializer, self.decisions,
            lambda *args: True,
            reconcile_verified=lambda **kwargs: (_ for _ in ()).throw(OSError("db unavailable")),
        )
        with self.assertRaises(SuccessorReviewPipelineError):
            pipeline.verify_and_reconcile(owner_id="owner-1", review_id="review-1")


if __name__ == "__main__":
    unittest.main()
