"""Tests for idempotent, approval-gated independent-review task creation."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.delegation_verifier import EvidenceCriterion
from automation.independent_review_coordinator import IndependentReviewCoordinator
from automation.independent_review_store import IndependentReviewConflict, IndependentReviewProposalStore
from automation.independent_review_materializer import (
    IndependentReviewTaskMaterializer, ReviewTaskMaterializationDenied,
)
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class IndependentReviewMaterializerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = str(Path(self.temp.name) / "yuki.sqlite3")
        self.workflow = WorkflowRunStore(self.db_path)
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, task: actor == "alice" and action in {"task:create", "task:read"},
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, self.db_path,
            [
                SpecialistAgent("executor", "Executor", frozenset({"research"}), "emit"),
                SpecialistAgent("reviewer", "Reviewer", frozenset({"review"}), "emit"),
            ],
            authorize=lambda actor, action, resource: actor == "alice"
            and action in {"agent:plan", "agent:read", "agent:dispatch"},
        )
        self.proposals = IndependentReviewProposalStore(
            self.db_path,
            authorize=lambda actor, action, resource: actor == "alice"
            and action in {"agent:review:propose", "agent:review:read", "agent:review:approve"},
        )
        self.reviews = IndependentReviewCoordinator(self.coordinator, self.proposals)
        self.available = set()
        self.materializer = IndependentReviewTaskMaterializer(
            self.reviews, database_path=self.db_path,
            authorize=lambda actor, action, resource: actor == "alice"
            and action in {"agent:review:materialize", "agent:review:execute"},
            evidence_available=lambda actor, review_id, ref, digest: actor == "alice" and len(review_id) == 32 and (ref, digest) in self.available,
        )

    def approved_review(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="materialize-review-plan",
            subtasks=[SubtaskSpec(
                "research", "Collect source evidence", ("research",),
                acceptance_criteria=(EvidenceCriterion("report", "artifact-report", "a" * 64, "The report must answer the stated research question with traceable source evidence."),),
            )],
        )
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE agent_plan_subtasks SET task_id=?, status='succeeded' WHERE plan_id=? AND subtask_id=?",
                ("source-task-1", plan.plan_id, "research"),
            )
        with patch.object(self.runtime, "get", return_value=SimpleNamespace(state="succeeded", task_id="source-task-1")):
            proposal = self.reviews.propose(actor_id="alice", plan_id=plan.plan_id, subtask_id="research")
            proposal = self.reviews.approve(
                actor_id="alice", review_id=proposal.review_id,
                expected_digest=proposal.evidence_manifest_digest, expected_version=proposal.version,
            )
        self.available.add(("artifact-report", "a" * 64))
        return proposal

    def test_materializes_separate_queued_approval_gated_task(self):
        proposal = self.approved_review()
        with patch.object(self.runtime, "get", side_effect=lambda actor_id, task_id: (
            SimpleNamespace(state="succeeded") if task_id == "source-task-1"
            else self._get_real_task(actor_id, task_id)
        )):
            task = self.materializer.materialize(actor_id="alice", review_id=proposal.review_id)
            self.assertEqual(task.state, "queued")
            self.assertEqual(task.name, f"review-reviewer-{proposal.review_id[:16]}")
            again = self.materializer.materialize(actor_id="alice", review_id=proposal.review_id)
        self.assertEqual(task.task_id, again.task_id)
        self.assertEqual(task.state, "queued")

    def _get_real_task(self, actor_id, task_id):
        return TaskRuntime.get(self.runtime, actor_id=actor_id, task_id=task_id)

    def test_task_binding_is_owner_and_manifest_scoped(self):
        proposal = self.approved_review()
        with patch.object(self.runtime, "get", side_effect=lambda actor_id, task_id: (
            SimpleNamespace(state="succeeded") if task_id == "source-task-1"
            else self._get_real_task(actor_id, task_id)
        )):
            task = self.materializer.materialize(actor_id="alice", review_id=proposal.review_id)
        self.assertEqual(
            self.materializer.get_task_id_for_review(
                actor_id="alice", review_id=proposal.review_id,
                manifest_digest=proposal.evidence_manifest_digest,
            ),
            task.task_id,
        )
        with self.assertRaises(ReviewTaskMaterializationDenied):
            self.materializer.get_task_id_for_review(
                actor_id="alice", review_id=proposal.review_id,
                manifest_digest="0" * 64,
            )
        with self.assertRaises(ReviewTaskMaterializationDenied):
            self.materializer.get_task_id_for_review(
                actor_id="mallory", review_id=proposal.review_id,
                manifest_digest=proposal.evidence_manifest_digest,
            )

    def test_missing_evidence_prevents_task_creation(self):
        proposal = self.approved_review()
        self.available.clear()
        with patch.object(self.runtime, "get", return_value=SimpleNamespace(state="succeeded")):
            with self.assertRaises(ReviewTaskMaterializationDenied):
                self.materializer.materialize(actor_id="alice", review_id=proposal.review_id)

    def test_unapproved_review_cannot_create_task(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="pending-review-plan",
            subtasks=[SubtaskSpec(
                "research", "Collect source evidence", ("research",),
                acceptance_criteria=(EvidenceCriterion("report", "artifact-report", "a" * 64, "The report must answer the stated research question with traceable source evidence."),),
            )],
        )
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE agent_plan_subtasks SET task_id=?, status='succeeded' WHERE plan_id=? AND subtask_id=?",
                ("source-task-2", plan.plan_id, "research"),
            )
        with patch.object(self.runtime, "get", return_value=SimpleNamespace(state="succeeded")):
            proposal = self.reviews.propose(actor_id="alice", plan_id=plan.plan_id, subtask_id="research")
        with self.assertRaises(IndependentReviewConflict):
            self.materializer.materialize(actor_id="alice", review_id=proposal.review_id)

    def test_disabled_reviewer_prevents_task_creation(self):
        proposal = self.approved_review()
        self.coordinator.set_agent_enabled(actor_id="alice", agent_id="reviewer", enabled=False)
        with patch.object(self.runtime, "get", return_value=SimpleNamespace(state="succeeded")):
            with self.assertRaises(IndependentReviewConflict):
                self.materializer.materialize(actor_id="alice", review_id=proposal.review_id)


if __name__ == "__main__":
    unittest.main()
