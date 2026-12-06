"""Tests for approval-gated successor review task materialization."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.independent_review_successors import ReviewSuccessorProposalStore
from automation.successor_review_materializer import (
    SuccessorReviewMaterializationDenied,
    SuccessorReviewMaterializer,
)
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class SuccessorReviewMaterializerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = str(Path(temp.name) / "yuki.sqlite3")
        self.workflow = WorkflowRunStore(self.db)
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "owner-1" and action in {"task:create", "task:read", "task:list"},
        )
        self.scope = {
            "owner_id": "owner-1", "mission_id": "mission-1", "plan_id": "plan-1", "subtask_id": "build",
            "executor_agent_id": "builder", "source_task_id": "task-source",
            "mission_version": 4, "source_task_state": "succeeded",
        }
        self.manifest = (
            ("criterion-1", "fresh-evidence-1", "b" * 64,
             "The delivered artifact satisfies the approved acceptance criterion."),
        )
        self.available = True
        self.store = ReviewSuccessorProposalStore(
            self.db,
            authorize=lambda actor, action, resource: actor == "owner-1" and action in {
                "agent:review:reopen", "agent:review:read",
            },
            predecessor_scope=lambda owner, review: {
                "owner_id": owner, "mission_id": "mission-1", "plan_id": "plan-1", "subtask_id": "build",
                "review_id": review, "decision_digest": "a" * 64,
                "outcome": "failed", "evidence_refs": ("old-evidence",),
                "executor_agent_id": "builder", "source_task_id": "task-source",
                "mission_version": 4, "source_task_state": "succeeded",
            },
            reviewer_eligible=lambda owner, reviewer, executor: reviewer == "reviewer" and reviewer != executor,
            manifest_resolver=lambda owner, predecessor, refs: self.manifest,
            audit=lambda event: None,
        )
        pending = self.store.create(
            owner_id="owner-1", supersedes_review_id="review-old",
            executor_agent_id="builder", reviewer_agent_id="reviewer",
            evidence_refs=("fresh-evidence-1",), idempotency_key="correction-1", confirm=True,
        )
        self.proposal = self.store.approve(
            owner_id="owner-1", successor_review_id=pending.successor_review_id,
            expected_digest=pending.manifest_digest, expected_version=1, confirm=True,
        )
        self.materializer = SuccessorReviewMaterializer(
            self.store, self.runtime, database_path=self.db,
            authorize=lambda actor, action, resource: actor == "owner-1" and action in {
                "agent:review:materialize", "agent:review:execute",
            },
            live_scope=lambda owner, proposal: dict(self.scope),
            reviewer_info=lambda owner, reviewer: {
                "agent_id": reviewer, "enabled": True,
                "capabilities": ["review"], "action": "emit",
            },
            manifest_resolver=lambda owner, proposal: self.manifest,
            evidence_available=lambda owner, review, ref, digest: (
                owner == "owner-1" and review == self.proposal.successor_review_id
                and ref == "fresh-evidence-1" and digest == "b" * 64 and self.available
            ),
        )

    def test_creates_one_queued_approval_gated_task_without_evidence_refs(self):
        task = self.materializer.materialize(
            owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
        )
        self.assertEqual(task.state, "queued")
        self.assertEqual(len(task.steps), 1)
        self.assertTrue(task.steps[0]["requires_approval"])
        self.assertEqual(task.steps[0]["action"], "emit")
        argument = json.loads(task.steps[0]["argument"])
        self.assertEqual(argument["supersedes_review_id"], "review-old")
        self.assertEqual(argument["mission_id"], "mission-1")
        self.assertEqual(argument["mission_version"], 4)
        self.assertEqual(argument["manifest_digest"], self.proposal.manifest_digest)
        self.assertNotIn("fresh-evidence-1", task.steps[0]["argument"])
        again = self.materializer.materialize(
            owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
        )
        self.assertEqual(task.task_id, again.task_id)
        self.assertEqual(1, len(self.runtime.list_tasks(actor_id="owner-1", limit=10)))

    def test_recovers_task_enqueue_when_materialization_mapping_commit_fails(self):
        # Task creation and the materialization index live in separate SQLite
        # transactions. Simulate a crash/failure after enqueue but before the
        # index commit, then prove the stable runtime idempotency key repairs it.
        with sqlite3.connect(self.db) as db:
            db.execute("""
                CREATE TRIGGER fail_materialization_mapping
                BEFORE INSERT ON successor_review_task_materializations
                BEGIN
                    SELECT RAISE(ABORT, 'simulated mapping-store failure');
                END
            """)

        with self.assertRaises(sqlite3.IntegrityError):
            self.materializer.materialize(
                owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
            )
        first_tasks = self.runtime.list_tasks(actor_id="owner-1", limit=10)
        self.assertEqual(len(first_tasks), 1)
        first_task_id = first_tasks[0].task_id

        with sqlite3.connect(self.db) as db:
            db.execute("DROP TRIGGER fail_materialization_mapping")

        recovered = self.materializer.materialize(
            owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
        )
        self.assertEqual(recovered.task_id, first_task_id)
        self.assertEqual(
            len(self.runtime.list_tasks(actor_id="owner-1", limit=10)), 1,
        )
        self.assertEqual(
            self.materializer.get_task_id_for_review(
                owner_id="owner-1",
                successor_review_id=self.proposal.successor_review_id,
                manifest_digest=self.proposal.manifest_digest,
            ),
            first_task_id,
        )

    def test_rejects_changed_mission_identity_before_enqueue(self):
        self.scope["mission_id"] = "mission-2"
        with self.assertRaises(SuccessorReviewMaterializationDenied):
            self.materializer.materialize(
                owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
            )
        self.assertEqual([], self.runtime.list_tasks(actor_id="owner-1", limit=10))

    def test_rejects_changed_mission_version_before_enqueue(self):
        self.scope["mission_version"] = 5
        with self.assertRaises(SuccessorReviewMaterializationDenied):
            self.materializer.materialize(
                owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
            )
        self.assertEqual([], self.runtime.list_tasks(actor_id="owner-1", limit=10))

    def test_rejects_missing_fresh_evidence_before_enqueue(self):
        self.available = False
        with self.assertRaises(SuccessorReviewMaterializationDenied):
            self.materializer.materialize(
                owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
            )
        self.assertEqual([], self.runtime.list_tasks(actor_id="owner-1", limit=10))

    def test_rejects_disabled_or_unqualified_reviewer(self):
        self.materializer._reviewer_info = lambda owner, reviewer: {
            "agent_id": reviewer, "enabled": False, "capabilities": ["research"], "action": "emit",
        }
        with self.assertRaises(SuccessorReviewMaterializationDenied):
            self.materializer.materialize(
                owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
            )

    def test_rejects_changed_criterion_id_after_owner_approval(self):
        changed = (("criterion-tampered", "fresh-evidence-1", "b" * 64,
                    "The delivered artifact satisfies the approved acceptance criterion."),)
        self.materializer._manifest_resolver = lambda owner, proposal: changed
        with self.assertRaises(SuccessorReviewMaterializationDenied):
            self.materializer.materialize(
                owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
            )
        self.assertEqual([], self.runtime.list_tasks(actor_id="owner-1", limit=10))

    def test_rejects_changed_evidence_digest_after_owner_approval(self):
        changed = (("criterion-1", "fresh-evidence-1", "d" * 64,
                    "The delivered artifact satisfies the approved acceptance criterion."),)
        self.materializer._manifest_resolver = lambda owner, proposal: changed
        with self.assertRaises(SuccessorReviewMaterializationDenied):
            self.materializer.materialize(
                owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
            )
        self.assertEqual([], self.runtime.list_tasks(actor_id="owner-1", limit=10))

    def test_rejects_changed_acceptance_statement_after_owner_approval(self):
        changed = (("criterion-1", "fresh-evidence-1", "b" * 64,
                    "A substituted acceptance contract."),)
        self.materializer._manifest_resolver = lambda owner, proposal: changed
        with self.assertRaises(SuccessorReviewMaterializationDenied):
            self.materializer.materialize(
                owner_id="owner-1", successor_review_id=self.proposal.successor_review_id,
            )
        self.assertEqual([], self.runtime.list_tasks(actor_id="owner-1", limit=10))

    def test_owner_and_materialization_permission_are_enforced(self):
        with self.assertRaises(SuccessorReviewMaterializationDenied):
            self.materializer.materialize(
                owner_id="other-owner", successor_review_id=self.proposal.successor_review_id,
            )


if __name__ == "__main__":
    unittest.main()
