import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_review_store import MissionReviewConflict, MissionReviewStore
from automation.mission_store import MissionStore
from automation.specialist_result import SpecialistResult
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class MissionReviewStoreFixture:

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "yuki.sqlite3")
        self.workflow = WorkflowRunStore(db)
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "task:read", "task:create", "task:claim", "task:complete",
            },
        )
        self.missions = MissionStore(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "mission:create", "mission:read", "mission:task:link",
                "mission:task:complete",
            },
        )
        self.missions.create(
            mission_id="review-mission", plan_id="review-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["provide analysis"],
            }]},
        )
        self.task = self.workflow.create(
            idempotency_key="review-mission-task", workflow_name="specialist",
            definition=[{"name": "analysis", "action": "emit", "argument": "research", "requires_approval": True}],
            owner_id="alice",
        )
        self.missions.link_task(
            mission_id="review-mission", owner_id="alice",
            subtask_id="research", task_id=self.task.run_id,
        )
        approved = self.workflow.approve(
            self.task.run_id, actor_id="alice", session_id="review-session",
            expected_version=self.task.version,
        )
        claimed = self.workflow.claim_next(worker_id="alice", lease_seconds=60)
        self.assertEqual(claimed.run_id, approved.run_id)
        payload = SpecialistResult(
            specialist="researcher", output="Findings based on supplied material.",
        ).to_payload()
        self.workflow.transition_with_event(
            claimed.run_id, expected_version=claimed.version, to_state="succeeded",
            event_kind="task.completed", actor_id="alice",
            event_payload={"state_version": claimed.version + 1},
            expected_lease_owner="alice", result=payload,
        )
        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="review-mission",
            subtask_id="research", task_id=self.task.run_id,
        )
        self.evidence = MissionEvidenceStore(self.missions, self.runtime)
        captured = self.evidence.capture(
            actor_id="alice", mission_id="review-mission",
            idempotency_key="review-snapshot-01",
        )
        self.snapshot_id = captured["snapshot_id"]
        self.authorized_reviewers = {"security-reviewer", "qa-reviewer"}
        self.store = MissionReviewStore(
            self.evidence,
            authorize=lambda actor, action, resource: (
                actor == "alice" and action in {
                    "mission:review:submit", "mission:review:read",
                }
            ),
            reviewer_authorized=lambda actor, mission, reviewer, snapshot: (
                actor == "alice" and mission == "review-mission"
                and snapshot == self.snapshot_id and reviewer in self.authorized_reviewers
            ),
        )

    def submit(self, reviewer, disposition, key, refs=("research",), rationale="Independent assessment."):
        return self.store.submit(
            actor_id="alice", snapshot_id=self.snapshot_id,
            reviewer_agent_id=reviewer, disposition=disposition,
            rationale=rationale, evidence_refs=refs, idempotency_key=key,
        )

class MissionReviewStoreTests(MissionReviewStoreFixture, unittest.TestCase):
    def test_independent_agreement_is_not_approval(self):
        self.submit("security-reviewer", "agree", "review-security-01")
        report = self.store.report(actor_id="alice", snapshot_id=self.snapshot_id)
        self.assertEqual(report["status"], "single_independent_review_no_approval_granted")
        self.assertFalse(report["approval_granted"])
        self.assertTrue(report["consensus_is_not_truth"])
        self.assertTrue(report["human_review_required"])

    def test_disagreement_is_explicit_not_majority_vote(self):
        self.submit("security-reviewer", "agree", "review-security-02")
        self.submit("qa-reviewer", "disagree", "review-qa-000002")
        report = self.store.report(actor_id="alice", snapshot_id=self.snapshot_id)
        self.assertEqual(report["status"], "conflicting_assessments")
        self.assertEqual(report["review_count"], 2)
        self.assertFalse(report["approval_granted"])

    def test_additional_evidence_request_is_not_agreement(self):
        self.submit("security-reviewer", "needs_more_evidence", "review-needs-001")
        self.assertEqual(
            self.store.report(actor_id="alice", snapshot_id=self.snapshot_id)["status"],
            "additional_evidence_requested",
        )

    def test_contributor_cannot_review_own_snapshot(self):
        with self.assertRaises(PermissionError):
            self.submit("researcher", "agree", "review-self-0001")

    def test_unassigned_reviewer_is_denied(self):
        with self.assertRaises(PermissionError):
            self.submit("unassigned", "agree", "review-unassigned-1")

    def test_review_references_must_belong_to_snapshot(self):
        with self.assertRaises(ValueError):
            self.submit("security-reviewer", "agree", "review-invalid-ref", refs=("other-task",))

    def test_idempotent_replay_and_conflicting_reuse(self):
        first = self.submit("security-reviewer", "agree", "review-replay-001")
        replay = self.submit("security-reviewer", "agree", "review-replay-001")
        self.assertEqual(first["review_id"], replay["review_id"])
        self.assertTrue(replay["replayed"])
        with self.assertRaises(MissionReviewConflict):
            self.submit(
                "security-reviewer", "disagree", "review-replay-001",
                rationale="Changed opinion",
            )
        with self.assertRaises(MissionReviewConflict):
            self.submit("security-reviewer", "agree", "review-another-01")

    def test_review_rows_are_append_only(self):
        self.submit("security-reviewer", "agree", "review-append-01")
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store._connect() as db:
                db.execute(
                    "UPDATE mission_specialist_reviews SET rationale='tampered'"
                )

    def test_cross_owner_read_is_not_found(self):
        with self.assertRaises(KeyError):
            self.store.report(actor_id="bob", snapshot_id=self.snapshot_id)


class MissionReviewStoreTests(MissionReviewStoreFixture, unittest.TestCase):
    pass


if __name__ == "__main__":
    unittest.main()
