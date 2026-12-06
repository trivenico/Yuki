import unittest

from automation.mission_conflict_resolution import MissionConflictResolutionStore
from automation.mission_quality_gate import MissionQualityGateService
from test_mission_review_store import MissionReviewStoreFixture


class MissionQualityGateTests(MissionReviewStoreFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.resolutions = MissionConflictResolutionStore(
            self.store,
            authorize=lambda actor, action, mission: (
                actor == "alice" and action in {
                    "mission:conflict:resolve", "mission:conflict:read",
                }
            ),
            human_authorized=lambda actor, mission, snapshot: (
                actor == "alice" and mission == "review-mission"
                and snapshot == self.snapshot_id
            ),
        )
        self.gate = MissionQualityGateService(
            self.evidence, self.store, self.resolutions,
            required_independent_reviews=2,
        )

    def report(self):
        return self.gate.report(actor_id="alice", snapshot_id=self.snapshot_id)

    def test_no_reviews_requires_independent_review(self):
        report = self.report()
        self.assertEqual(report["quality_gate_status"], "awaiting_independent_review")
        self.assertEqual(report["next_action"], "assign_independent_reviewers")
        self.assertFalse(report["approval_granted"])
        self.assertFalse(report["mission_accepted"])

    def test_single_review_is_not_enough(self):
        self.submit("security-reviewer", "agree", "quality-single-review-01")
        report = self.report()
        self.assertEqual(
            report["quality_gate_status"], "awaiting_additional_independent_review",
        )
        self.assertEqual(report["independent_review_count"], 1)

    def test_agreement_still_requires_human_acceptance(self):
        self.submit("security-reviewer", "agree", "quality-review-security-01")
        self.submit("qa-reviewer", "agree", "quality-review-qa-000001")
        report = self.report()
        self.assertEqual(report["quality_gate_status"], "awaiting_human_acceptance")
        self.assertEqual(report["next_action"], "obtain_separate_human_mission_acceptance")
        self.assertFalse(report["approval_granted"])
        self.assertFalse(report["mission_accepted"])
        self.assertFalse(report["externally_verified"])

    def test_conflict_requires_human_disposition_and_preserves_dissent(self):
        self.submit("security-reviewer", "agree", "quality-conflict-security")
        self.submit("qa-reviewer", "disagree", "quality-conflict-qa-000001")
        report = self.report()
        self.assertEqual(report["quality_gate_status"], "awaiting_human_conflict_resolution")
        self.assertTrue(report["dissent_preserved"])
        selected = report["reviews"][0]["review_id"]
        self.resolutions.resolve(
            actor_id="alice", snapshot_id=self.snapshot_id,
            decision="select_assessment", selected_review_id=selected,
            rationale="Human reviewer selected this assessment for follow-up.",
            idempotency_key="quality-resolution-0001",
        )
        resolved = self.report()
        self.assertEqual(
            resolved["quality_gate_status"], "assessment_selected_pending_acceptance",
        )
        self.assertTrue(resolved["dissent_preserved"])
        self.assertFalse(resolved["approval_granted"])
        self.assertFalse(resolved["mission_accepted"])

    def test_request_more_evidence_requires_a_new_snapshot(self):
        self.submit("security-reviewer", "needs_more_evidence", "quality-more-evidence")
        report = self.report()
        self.assertEqual(report["quality_gate_status"], "awaiting_human_conflict_resolution")
        self.resolutions.resolve(
            actor_id="alice", snapshot_id=self.snapshot_id,
            decision="request_more_evidence", selected_review_id=None,
            rationale="Additional source material is required.",
            idempotency_key="quality-resolution-more-evidence",
        )
        resolved = self.report()
        self.assertEqual(resolved["quality_gate_status"], "additional_evidence_required")
        self.assertEqual(resolved["next_action"], "prepare_new_evidence_snapshot")
        self.assertFalse(resolved["mission_accepted"])


    def test_incomplete_evidence_blocks_review_progression(self):
        self.missions.create(
            mission_id="quality-incomplete-mission",
            plan_id="quality-incomplete-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "pending-work", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["complete the work"],
            }]},
        )
        captured = self.evidence.capture(
            actor_id="alice", mission_id="quality-incomplete-mission",
            idempotency_key="quality-incomplete-snapshot",
        )
        report = self.gate.report(
            actor_id="alice", snapshot_id=captured["snapshot_id"],
        )
        self.assertEqual(report["quality_gate_status"], "evidence_incomplete")
        self.assertEqual(
            report["next_action"], "complete_or_reconcile_remaining_subtasks",
        )
        self.assertEqual(report["incomplete_subtasks"], ["pending-work"])
        self.assertFalse(report["mission_accepted"])


if __name__ == "__main__":
    unittest.main()
