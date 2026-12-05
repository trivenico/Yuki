"""Integration tests for owner-authorized successor review reconciliation."""
import sqlite3
from dataclasses import replace
import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import (
    SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec,
)
from automation.delegation_verifier import EvidenceCriterion
from automation.independent_review_successors import ReviewSuccessorProposalStore
from automation.successor_review_decisions import (
    SuccessorCriterionAssessment, SuccessorReviewDecisionStore,
)
from automation.successor_review_reconciliation import (
    SuccessorReviewReconciliationConflict, SuccessorReviewReconciler,
)
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class SuccessorReviewReconciliationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = str(Path(temp.name) / "yuki.sqlite3")
        self.workflow = WorkflowRunStore(self.db)
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "task:create", "task:read", "task:complete",
            },
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, self.db,
            [
                SpecialistAgent("writer", "Writer", frozenset({"write"}), "emit"),
                SpecialistAgent("reviewer", "Reviewer", frozenset({"review"}), "emit"),
            ],
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "agent:plan", "agent:read", "agent:review:reconcile",
            },
        )
        self.source_task = self._succeeded_task("source-task")
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="successor-reconcile-plan",
            subtasks=(SubtaskSpec(
                "build", "Build the artifact", ("write",), requires_approval=False,
                acceptance_criteria=(EvidenceCriterion(
                    "criterion-1", "evidence-old", "c" * 64,
                    "The delivered artifact satisfies the approved criterion.",
                ),),
            ),),
        )
        with sqlite3.connect(self.db) as db:
            db.execute(
                "UPDATE agent_plan_subtasks SET status='succeeded', task_id=? "
                "WHERE plan_id=? AND subtask_id='build'",
                (self.source_task.task_id, plan.plan_id),
            )
            db.execute("""
                INSERT INTO agent_subtask_semantic_review_history(
                    plan_id, subtask_id, review_id, reviewer_agent_id, reviewer_task_id,
                    manifest_digest, outcome, decision_digest, decision_json, created_at
                ) VALUES (?, 'build', 'review-old', 'reviewer', 'old-reviewer-task',
                          ?, 'failed', ?, '{}', '2026-12-01T00:00:00+00:00')
            """, ("d" * 64, "a" * 64))
            db.execute("""
                INSERT INTO agent_subtask_active_semantic_reviews(
                    plan_id, subtask_id, active_review_id, updated_at
                ) VALUES (?, 'build', 'review-old', '2026-12-01T00:00:00+00:00')
            """, (plan.plan_id,))
        self.plan_id = plan.plan_id
        self.reviewer_task = self._succeeded_task("reviewer-task")
        self.proposal_store = ReviewSuccessorProposalStore(
            self.db,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "agent:review:reopen", "agent:review:read",
            },
            predecessor_scope=self._predecessor_scope,
            reviewer_eligible=lambda owner, reviewer, executor: reviewer == "reviewer" and reviewer != executor,
            manifest_resolver=lambda owner, predecessor, refs: tuple(
                ("criterion-1", ref, "b" * 64, "The delivered artifact satisfies the approved criterion.")
                for ref in refs
            ),
            audit=lambda event: None,
        )
        pending = self.proposal_store.create(
            owner_id="alice", supersedes_review_id="review-old",
            reviewer_agent_id="reviewer", evidence_refs=("fresh-evidence",),
            idempotency_key="successor-reconcile", confirm=True,
        )
        self.proposal = self.proposal_store.approve(
            owner_id="alice", successor_review_id=pending.successor_review_id,
            expected_digest=pending.manifest_digest, expected_version=1, confirm=True,
        )

    def _succeeded_task(self, key):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key=key, name=key,
            steps=[{"name": "work", "action": "emit", "argument": "done", "requires_approval": False}],
        )
        claimed = self.workflow.claim_next(worker_id="test-worker")
        self.assertEqual(claimed.run_id, task.task_id)
        return self.runtime.complete(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            worker_id="test-worker", result={"completed": True},
        )

    def _predecessor_scope(self, owner, review):
        plan = self.coordinator.get_plan(actor_id=owner, plan_id=self.plan_id)
        subtask = next(item for item in plan.subtasks if item.subtask_id == "build")
        return {
            "owner_id": owner, "plan_id": self.plan_id, "subtask_id": "build",
            "review_id": review, "decision_digest": "a" * 64,
            "outcome": "failed", "evidence_refs": ("evidence-old",),
            "executor_agent_id": subtask.agent_id, "source_task_id": self.source_task.task_id,
            "mission_version": plan.mission_version, "source_task_state": "succeeded",
        }

    def _decision_store(self, outcome="verified"):
        manifest = ((
            "criterion-1", "fresh-evidence", "b" * 64,
            "The delivered artifact satisfies the approved criterion.",
        ),)
        store = SuccessorReviewDecisionStore(
            self.db,
            authorize=lambda actor, action, resource: (
                actor == "reviewer" and action == "agent:review:decide"
            ) or (actor == "alice" and action == "agent:review:read"),
            review_scope=lambda reviewer, review: {
                "owner_id": "alice", "review_id": review, "reviewer_agent_id": reviewer,
                "reviewer_task_id": self.reviewer_task.task_id,
                "plan_id": self.plan_id, "subtask_id": "build",
                "executor_agent_id": self.proposal.executor_agent_id,
                "supersedes_review_id": "review-old",
                "supersedes_decision_digest": "a" * 64,
                "predecessor_decision_digest": "a" * 64,
                "predecessor_outcome": "failed",
                "predecessor_evidence_refs": ("evidence-old",),
                "successor_evidence_refs": ("fresh-evidence",),
                "manifest_digest": self.proposal.manifest_digest,
                "source_task_id": self.proposal.source_task_id,
                "mission_version": self.proposal.mission_version,
                "evidence_manifest": manifest,
            },
            task_state=lambda reviewer, task_id: self.runtime.get(
                actor_id="alice", task_id=task_id,
            ).state,
            audit=lambda event: None,
        )
        status = outcome
        decision = store.record(
            reviewer_agent_id="reviewer", review_id=self.proposal.successor_review_id,
            assessments=(SuccessorCriterionAssessment(
                "criterion-1", status, ("fresh-evidence",),
                "The artifact was independently assessed against the approved criterion.",
                "The delivered artifact satisfies the approved criterion.",
            ),),
        )
        return store, decision

    def test_verified_successor_advances_active_pointer_atomically(self):
        decision_store, _ = self._decision_store()
        reconciler = SuccessorReviewReconciler(
            self.coordinator, self.proposal_store, decision_store,
            evidence_verifier=lambda owner, proposal, decision: True,
        )
        result = reconciler.reconcile(
            actor_id="alice", successor_review_id=self.proposal.successor_review_id, confirm=True,
        )
        self.assertTrue(result["reconciled"])
        self.assertEqual(result["active_review_id"], self.proposal.successor_review_id)
        self.assertFalse(result["dispatched"])
        plan = self.coordinator.get_plan(actor_id="alice", plan_id=self.plan_id)
        self.assertEqual(plan.subtasks[0].semantic_review_status, "verified")
        self.assertEqual(plan.mission_version, self.proposal.mission_version + 1)

    def test_rejects_decision_manifest_mismatch_before_evidence_verification(self):
        decision_store, decision = self._decision_store()
        decision_store.get = lambda *, owner_id, review_id: replace(
            decision, manifest_digest="e" * 64,
        )
        verifier_called = []
        reconciler = SuccessorReviewReconciler(
            self.coordinator, self.proposal_store, decision_store,
            evidence_verifier=lambda owner, proposal, decision: verifier_called.append(True) or True,
        )
        with self.assertRaisesRegex(
            SuccessorReviewReconciliationConflict, "does not match the owner-approved proposal",
        ):
            reconciler.reconcile(
                actor_id="alice", successor_review_id=self.proposal.successor_review_id, confirm=True,
            )
        self.assertEqual([], verifier_called)
        plan = self.coordinator.get_plan(actor_id="alice", plan_id=self.plan_id)
        self.assertEqual(plan.subtasks[0].semantic_review_status, "failed")
        self.assertEqual(plan.mission_version, self.proposal.mission_version)

    def test_unverified_deterministic_evidence_keeps_predecessor_active(self):
        decision_store, _ = self._decision_store()
        reconciler = SuccessorReviewReconciler(
            self.coordinator, self.proposal_store, decision_store,
            evidence_verifier=lambda owner, proposal, decision: False,
        )
        with self.assertRaises(SuccessorReviewReconciliationConflict):
            reconciler.reconcile(
                actor_id="alice", successor_review_id=self.proposal.successor_review_id, confirm=True,
            )
        plan = self.coordinator.get_plan(actor_id="alice", plan_id=self.plan_id)
        self.assertEqual(plan.subtasks[0].semantic_review_status, "failed")
        self.assertEqual(plan.mission_version, self.proposal.mission_version)

    def test_failed_successor_decision_is_recorded_but_does_not_replace_active_predecessor(self):
        decision_store, _ = self._decision_store(outcome="failed")
        reconciler = SuccessorReviewReconciler(
            self.coordinator, self.proposal_store, decision_store,
            evidence_verifier=lambda owner, proposal, decision: True,
        )
        result = reconciler.reconcile(
            actor_id="alice", successor_review_id=self.proposal.successor_review_id, confirm=True,
        )
        self.assertTrue(result["decision_recorded"])
        self.assertFalse(result["reconciled"])
        self.assertFalse(result["active_pointer_advanced"])
        self.assertEqual(result["active_review_id"], "review-old")
        plan = self.coordinator.get_plan(actor_id="alice", plan_id=self.plan_id)
        self.assertEqual(plan.subtasks[0].semantic_review_status, "failed")
        self.assertEqual(plan.mission_version, self.proposal.mission_version)
        with sqlite3.connect(self.db) as db:
            history = db.execute(
                "SELECT COUNT(*) FROM agent_subtask_semantic_review_history "
                "WHERE plan_id=? AND review_id=?",
                (self.plan_id, self.proposal.successor_review_id),
            ).fetchone()[0]
        self.assertEqual(history, 1)

    def test_new_attempt_can_supersede_a_failed_successor_without_losing_history(self):
        first_decision_store, first_decision = self._decision_store(outcome="failed")
        first_reconciler = SuccessorReviewReconciler(
            self.coordinator, self.proposal_store, first_decision_store,
            evidence_verifier=lambda owner, proposal, decision: True,
        )
        first_result = first_reconciler.reconcile(
            actor_id="alice", successor_review_id=self.proposal.successor_review_id, confirm=True,
        )
        self.assertFalse(first_result["active_pointer_advanced"])
        second_reviewer_task = self._succeeded_task("reviewer-task-second-attempt")

        def second_predecessor_scope(owner, review):
            plan = self.coordinator.get_plan(actor_id=owner, plan_id=self.plan_id)
            subtask = next(item for item in plan.subtasks if item.subtask_id == "build")
            return {
                "owner_id": owner, "plan_id": self.plan_id, "subtask_id": "build",
                "review_id": review, "decision_digest": first_decision.decision_digest,
                "outcome": "failed", "evidence_refs": ("fresh-evidence",),
                "executor_agent_id": subtask.agent_id, "source_task_id": self.source_task.task_id,
                "mission_version": plan.mission_version, "source_task_state": "succeeded",
            }

        second_proposal_store = ReviewSuccessorProposalStore(
            self.db,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "agent:review:reopen", "agent:review:read",
            },
            predecessor_scope=second_predecessor_scope,
            reviewer_eligible=lambda owner, reviewer, executor: reviewer == "reviewer" and reviewer != executor,
            manifest_resolver=lambda owner, predecessor, refs: tuple(
                ("criterion-1", ref, "d" * 64, "The delivered artifact satisfies the approved criterion.")
                for ref in refs
            ),
            audit=lambda event: None,
        )
        pending = second_proposal_store.create(
            owner_id="alice", supersedes_review_id=self.proposal.successor_review_id,
            reviewer_agent_id="reviewer", evidence_refs=("fresh-evidence-2",),
            idempotency_key="successor-reconcile-second", confirm=True,
        )
        second_proposal = second_proposal_store.approve(
            owner_id="alice", successor_review_id=pending.successor_review_id,
            expected_digest=pending.manifest_digest, expected_version=1, confirm=True,
        )
        second_manifest = ((
            "criterion-1", "fresh-evidence-2", "d" * 64,
            "The delivered artifact satisfies the approved criterion.",
        ),)
        second_decision_store = SuccessorReviewDecisionStore(
            self.db,
            authorize=lambda actor, action, resource: (
                actor == "reviewer" and action == "agent:review:decide"
            ) or (actor == "alice" and action == "agent:review:read"),
            review_scope=lambda reviewer, review: {
                "owner_id": "alice", "review_id": review, "reviewer_agent_id": reviewer,
                "reviewer_task_id": second_reviewer_task.task_id,
                "plan_id": self.plan_id, "subtask_id": "build",
                "executor_agent_id": second_proposal.executor_agent_id,
                "supersedes_review_id": self.proposal.successor_review_id,
                "supersedes_decision_digest": first_decision.decision_digest,
                "predecessor_decision_digest": first_decision.decision_digest,
                "predecessor_outcome": "failed",
                "predecessor_evidence_refs": ("fresh-evidence",),
                "successor_evidence_refs": ("fresh-evidence-2",),
                "manifest_digest": second_proposal.manifest_digest,
                "source_task_id": second_proposal.source_task_id,
                "mission_version": second_proposal.mission_version,
                "evidence_manifest": second_manifest,
            },
            task_state=lambda reviewer, task_id: self.runtime.get(
                actor_id="alice", task_id=task_id,
            ).state,
            audit=lambda event: None,
        )
        second_decision_store.record(
            reviewer_agent_id="reviewer", review_id=second_proposal.successor_review_id,
            assessments=(SuccessorCriterionAssessment(
                "criterion-1", "verified", ("fresh-evidence-2",),
                "The second attempt satisfies the approved criterion.",
                "The delivered artifact satisfies the approved criterion.",
            ),),
        )
        second_reconciler = SuccessorReviewReconciler(
            self.coordinator, second_proposal_store, second_decision_store,
            evidence_verifier=lambda owner, proposal, decision: True,
        )
        second_result = second_reconciler.reconcile(
            actor_id="alice", successor_review_id=second_proposal.successor_review_id, confirm=True,
        )
        self.assertTrue(second_result["active_pointer_advanced"])
        self.assertEqual(second_result["active_review_id"], second_proposal.successor_review_id)
        plan = self.coordinator.get_plan(actor_id="alice", plan_id=self.plan_id)
        self.assertEqual(plan.subtasks[0].semantic_review_status, "verified")
        self.assertEqual(plan.mission_version, self.proposal.mission_version + 1)


if __name__ == "__main__":
    unittest.main()
