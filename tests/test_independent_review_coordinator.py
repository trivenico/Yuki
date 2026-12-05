"""Integration tests for live-state validation around independent reviews."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from automation.agent_coordinator import (
    SpecialistAgent,
    SpecialistAgentCoordinator,
    SubtaskSpec,
)
from automation.delegation_verifier import EvidenceCriterion
from automation.independent_review_coordinator import IndependentReviewCoordinator
from automation.independent_review_store import (
    IndependentReviewConflict,
    IndependentReviewProposalStore,
)
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class IndependentReviewCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = str(Path(self.temp.name) / "yuki.sqlite3")
        self.workflow_store = WorkflowRunStore(self.db_path)
        self.runtime = TaskRuntime(
            self.workflow_store,
            authorize=lambda actor, action, task: actor == "alice"
            and action in {"task:create", "task:read"},
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime,
            self.db_path,
            [
                SpecialistAgent("executor", "Executor", frozenset({"research"}), "emit"),
                SpecialistAgent("reviewer", "Reviewer", frozenset({"review"}), "emit"),
            ],
            authorize=lambda actor, action, resource: actor == "alice"
            and action in {"agent:plan", "agent:read", "agent:dispatch"},
        )
        self.review_store = IndependentReviewProposalStore(
            self.db_path,
            authorize=lambda actor, action, resource: actor == "alice"
            and action in {
                "agent:review:propose", "agent:review:read", "agent:review:approve",
            },
        )
        self.reviews = IndependentReviewCoordinator(self.coordinator, self.review_store)

    def succeeded_plan(self):
        plan = self.coordinator.submit(
            actor_id="alice",
            idempotency_key="reviewable-plan",
            subtasks=[SubtaskSpec(
                "research", "Collect and summarize approved sources", ("research",),
                acceptance_criteria=(
                    EvidenceCriterion("report", "artifact-report", "a" * 64, "The report must answer the stated research question with traceable source evidence."),
                    EvidenceCriterion("tests", "artifact-test-results", "b" * 64, "Automated tests must pass and include their execution output."),
                ),
            )],
        )
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE agent_plan_subtasks SET task_id=?, status='succeeded' "
                "WHERE plan_id=? AND subtask_id=?",
                ("task-review-source", plan.plan_id, "research"),
            )
        return plan

    def test_proposal_uses_only_declared_refs_and_distinct_live_reviewer(self):
        plan = self.succeeded_plan()
        with patch.object(
            self.runtime, "get", return_value=SimpleNamespace(state="succeeded"),
        ):
            proposal = self.reviews.propose(
                actor_id="alice", plan_id=plan.plan_id, subtask_id="research",
            )
        self.assertEqual(proposal.executor_agent_id, "executor")
        self.assertEqual(proposal.reviewer_agent_id, "reviewer")
        self.assertEqual(
            proposal.evidence_refs,
            ("artifact-report", "artifact-test-results"),
        )
        self.assertEqual(
            proposal.evidence_manifest,
            (
                ("report", "artifact-report", "a" * 64, "The report must answer the stated research question with traceable source evidence."),
                ("tests", "artifact-test-results", "b" * 64, "Automated tests must pass and include their execution output."),
            ),
        )
        self.assertEqual(proposal.status, "pending_approval")

    def test_legacy_criterion_without_approved_statement_is_not_reviewable(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="legacy-review-plan",
            subtasks=[SubtaskSpec(
                "research", "Collect sources", ("research",),
                acceptance_criteria=(EvidenceCriterion("report", "artifact-report", "a" * 64),),
            )],
        )
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "UPDATE agent_plan_subtasks SET task_id=?, status='succeeded' WHERE plan_id=? AND subtask_id=?",
                ("legacy-source-task", plan.plan_id, "research"),
            )
        with patch.object(self.runtime, "get", return_value=SimpleNamespace(state="succeeded")):
            with self.assertRaises(IndependentReviewConflict):
                self.reviews.propose(actor_id="alice", plan_id=plan.plan_id, subtask_id="research")

    def test_proposal_rejects_nonterminal_authoritative_task(self):
        plan = self.succeeded_plan()
        with patch.object(
            self.runtime, "get", return_value=SimpleNamespace(state="running"),
        ):
            with self.assertRaises(IndependentReviewConflict):
                self.reviews.propose(
                    actor_id="alice", plan_id=plan.plan_id, subtask_id="research",
                )

    def test_approval_revalidates_live_reviewer_and_authoritative_task(self):
        plan = self.succeeded_plan()
        with patch.object(
            self.runtime, "get", return_value=SimpleNamespace(state="succeeded"),
        ):
            proposal = self.reviews.propose(
                actor_id="alice", plan_id=plan.plan_id, subtask_id="research",
            )
            approved = self.reviews.approve(
                actor_id="alice", review_id=proposal.review_id,
                expected_digest=proposal.evidence_manifest_digest,
                expected_version=proposal.version,
            )
        self.assertEqual(approved.status, "approved_pending_task")
        self.assertEqual(approved.version, 2)

    def test_approval_fails_if_expected_artifact_digest_changes(self):
        import json
        plan = self.succeeded_plan()
        with patch.object(
            self.runtime, "get", return_value=SimpleNamespace(state="succeeded"),
        ):
            proposal = self.reviews.propose(
                actor_id="alice", plan_id=plan.plan_id, subtask_id="research",
            )
            with sqlite3.connect(self.db_path) as db:
                db.execute(
                    "UPDATE agent_plan_subtasks SET acceptance_criteria_json=? "
                    "WHERE plan_id=? AND subtask_id=?",
                    (json.dumps([
                        {"criterion_id": "report", "evidence_ref": "artifact-report", "expected_sha256": "c" * 64, "acceptance_statement": "The report must answer the stated research question with traceable source evidence."},
                        {"criterion_id": "tests", "evidence_ref": "artifact-test-results", "expected_sha256": "b" * 64, "acceptance_statement": "Automated tests must pass and include their execution output."},
                    ]), plan.plan_id, "research"),
                )
            with self.assertRaises(IndependentReviewConflict):
                self.reviews.approve(
                    actor_id="alice", review_id=proposal.review_id,
                    expected_digest=proposal.evidence_manifest_digest,
                    expected_version=proposal.version,
                )

    def test_approval_fails_if_reviewer_is_disabled_after_proposal(self):
        plan = self.succeeded_plan()
        with patch.object(
            self.runtime, "get", return_value=SimpleNamespace(state="succeeded"),
        ):
            proposal = self.reviews.propose(
                actor_id="alice", plan_id=plan.plan_id, subtask_id="research",
            )
            self.coordinator.set_agent_enabled(
                actor_id="alice", agent_id="reviewer", enabled=False,
            )
            with self.assertRaises(IndependentReviewConflict):
                self.reviews.approve(
                    actor_id="alice", review_id=proposal.review_id,
                    expected_digest=proposal.evidence_manifest_digest,
                    expected_version=proposal.version,
                )
        self.assertEqual(
            self.review_store.get(owner_id="alice", review_id=proposal.review_id).status,
            "pending_approval",
        )

    def test_owner_isolation_is_preserved(self):
        plan = self.succeeded_plan()
        with self.assertRaises(PermissionError):
            self.reviews.propose(
                actor_id="mallory", plan_id=plan.plan_id, subtask_id="research",
            )


if __name__ == "__main__":
    unittest.main()
