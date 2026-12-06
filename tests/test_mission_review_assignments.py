import unittest

from automation.mission_review_assignments import (
    MissionReviewAssignmentConflict, MissionReviewAssignmentStore,
)
from automation.mission_review_store import MissionReviewStore
from test_mission_review_store import MissionReviewStoreFixture


class MissionReviewAssignmentTests(MissionReviewStoreFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        holder = {}
        self.assigned_reviews = MissionReviewStore(
            self.evidence,
            authorize=lambda actor, action, mission: (
                actor == "alice" and action in {
                    "mission:review:submit", "mission:review:read",
                    "mission:review:assign",
                }
            ),
            reviewer_authorized=lambda actor, mission, reviewer, snapshot: (
                actor == "alice" and reviewer in {
                    "security-reviewer", "qa-reviewer", "researcher",
                }
            ),
            reviewer_assignment_check=lambda actor, mission, snapshot, reviewer: (
                holder["assignments"].is_assigned(
                    actor_id=actor, snapshot_id=snapshot,
                    reviewer_agent_id=reviewer,
                )
            ),
        )
        self.assignments = MissionReviewAssignmentStore(
            self.evidence, self.assigned_reviews,
            authorize=lambda actor, action, mission: (
                actor == "alice" and action == "mission:review:assign"
            ),
        )
        holder["assignments"] = self.assignments

    def test_assigns_bounded_independent_reviewers_and_is_idempotent(self):
        result = self.assignments.assign(
            actor_id="alice", snapshot_id=self.snapshot_id,
            reviewer_agent_ids=["security-reviewer", "qa-reviewer"],
            idempotency_key="mission-review-batch-001",
        )
        self.assertFalse(result["replayed"])
        self.assertEqual(
            {item["reviewer_agent_id"] for item in result["assignments"]},
            {"security-reviewer", "qa-reviewer"},
        )
        replay = self.assignments.assign(
            actor_id="alice", snapshot_id=self.snapshot_id,
            reviewer_agent_ids=["qa-reviewer", "security-reviewer"],
            idempotency_key="mission-review-batch-001",
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(replay["assignments"]), 2)
        self.assertEqual(len(self.assignments.list_assignments(
            actor_id="alice", snapshot_id=self.snapshot_id,
        )), 2)

    def test_submission_requires_assignment_when_enforcement_is_configured(self):
        with self.assertRaises(PermissionError):
            self.assigned_reviews.submit(
                actor_id="alice", snapshot_id=self.snapshot_id,
                reviewer_agent_id="security-reviewer", disposition="agree",
                rationale="Independent review.", evidence_refs=[],
                idempotency_key="mission-review-unassigned",
            )
        self.assignments.assign(
            actor_id="alice", snapshot_id=self.snapshot_id,
            reviewer_agent_ids=["security-reviewer"],
            idempotency_key="mission-review-assigned-001",
        )
        result = self.assigned_reviews.submit(
            actor_id="alice", snapshot_id=self.snapshot_id,
            reviewer_agent_id="security-reviewer", disposition="agree",
            rationale="Independent review.", evidence_refs=[],
            idempotency_key="mission-review-assigned-002",
        )
        self.assertFalse(result["replayed"])

    def test_contributor_and_ineligible_reviewer_are_rejected(self):
        with self.assertRaises(PermissionError):
            self.assignments.assign(
                actor_id="alice", snapshot_id=self.snapshot_id,
                reviewer_agent_ids=["researcher"],
                idempotency_key="mission-review-self-assign",
            )
        with self.assertRaises(PermissionError):
            self.assignments.assign(
                actor_id="alice", snapshot_id=self.snapshot_id,
                reviewer_agent_ids=["unknown-reviewer"],
                idempotency_key="mission-review-invalid-assign",
            )

    def test_conflicting_reassignment_and_idempotency_replay_are_rejected(self):
        self.assignments.assign(
            actor_id="alice", snapshot_id=self.snapshot_id,
            reviewer_agent_ids=["security-reviewer", "qa-reviewer"],
            idempotency_key="mission-review-conflict-001",
        )
        with self.assertRaises(MissionReviewAssignmentConflict):
            self.assignments.assign(
                actor_id="alice", snapshot_id=self.snapshot_id,
                reviewer_agent_ids=["security-reviewer"],
                idempotency_key="mission-review-conflict-001",
            )
        with self.assertRaises(MissionReviewAssignmentConflict):
            self.assignments.assign(
                actor_id="alice", snapshot_id=self.snapshot_id,
                reviewer_agent_ids=["security-reviewer"],
                idempotency_key="mission-review-conflict-002",
            )

    def test_assignment_authorization_fails_closed(self):
        denied = MissionReviewAssignmentStore(
            self.evidence, self.assigned_reviews,
            authorize=lambda *_: False,
        )
        with self.assertRaises(PermissionError):
            denied.assign(
                actor_id="alice", snapshot_id=self.snapshot_id,
                reviewer_agent_ids=["security-reviewer"],
                idempotency_key="mission-review-denied-001",
            )


    def test_trusted_coordinator_filters_contributors_and_replays_batch(self):
        from automation.mission_review_assignments import MissionReviewAssignmentCoordinator
        calls = []
        coordinator = MissionReviewAssignmentCoordinator(
            self.assignments,
            resolve_candidates=lambda actor, mission, snapshot: (
                calls.append((actor, mission, snapshot))
                or ["researcher", "security-reviewer", "qa-reviewer", "security-reviewer"]
            ),
        )
        first = coordinator.assign_independent_reviewers(
            actor_id="alice", snapshot_id=self.snapshot_id,
            required_count=2, idempotency_key="mission-review-coordinator-01",
        )
        self.assertFalse(first["replayed"])
        self.assertEqual(
            {item["reviewer_agent_id"] for item in first["assignments"]},
            {"security-reviewer", "qa-reviewer"},
        )
        replay = coordinator.assign_independent_reviewers(
            actor_id="alice", snapshot_id=self.snapshot_id,
            required_count=2, idempotency_key="mission-review-coordinator-01",
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(calls), 1)
        from automation.mission_review_assignments import MissionReviewAssignmentConflict
        with self.assertRaises(MissionReviewAssignmentConflict):
            coordinator.assign_independent_reviewers(
                actor_id="alice", snapshot_id=self.snapshot_id,
                required_count=1, idempotency_key="mission-review-coordinator-01",
            )


if __name__ == "__main__":
    unittest.main()
