import sqlite3
import unittest

from automation.mission_conflict_resolution import MissionConflictResolutionStore
from automation.mission_quality_gate import MissionQualityGateService
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.mission_recovery_outcomes import (
    MissionRecoveryOutcomeConflict, MissionRecoveryOutcomeStore,
)
from test_mission_review_store import MissionReviewStoreFixture


class MissionRecoveryOutcomeTests(MissionReviewStoreFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.resolutions = MissionConflictResolutionStore(
            self.store,
            authorize=lambda actor, action, mission: actor == "alice" and action in {
                "mission:conflict:resolve", "mission:conflict:read",
            },
            human_authorized=lambda actor, mission, snapshot: actor == "alice",
        )
        self.gate = MissionQualityGateService(
            self.evidence, self.store, self.resolutions,
            required_independent_reviews=2,
        )
        self.outcomes = MissionRecoveryOutcomeStore(
            self.evidence, self.gate,
            authorize=lambda actor, action, mission: actor == "alice" and action in {
                "mission:recovery:outcome:record", "mission:recovery:outcome:read",
            },
        )

    def later_snapshot(self, key):
        with self.missions._connect() as db:
            db.execute(
                "UPDATE missions SET version=version+1 WHERE mission_id='review-mission'"
            )
        result = self.evidence.capture(
            actor_id="alice", mission_id="review-mission", idempotency_key=key,
        )
        self.snapshot_id = result["snapshot_id"]
        self.submit("security-reviewer", "agree", "outcome-security-" + key[-8:])
        self.submit("qa-reviewer", "agree", "outcome-qa-" + key[-8:])
        return result

    def test_records_observed_improvement_without_claiming_causation(self):
        before = self.snapshot_id
        after = self.later_snapshot("outcome-after-0001")
        result = self.outcomes.record(
            actor_id="alice", before_snapshot_id=before,
            after_snapshot_id=after["snapshot_id"],
            idempotency_key="outcome-observation-01", plan_id=None,
        )
        self.assertEqual(result["outcome"]["category"], "observed_improvement")
        self.assertEqual(result["outcome"]["interpretation"], "observational_not_causal")
        self.assertFalse(result["outcome"]["mission_accepted"])
        self.assertFalse(result["outcome"]["externally_verified"])
        self.assertEqual(result["outcome"]["automatic_actions_taken"], 0)

    def test_idempotent_replay_and_integrity_read(self):
        before = self.snapshot_id
        after = self.later_snapshot("outcome-after-0002")
        first = self.outcomes.record(
            actor_id="alice", before_snapshot_id=before,
            after_snapshot_id=after["snapshot_id"],
            idempotency_key="outcome-observation-02",
        )
        replay = self.outcomes.record(
            actor_id="alice", before_snapshot_id=before,
            after_snapshot_id=after["snapshot_id"],
            idempotency_key="outcome-observation-02",
        )
        self.assertEqual(first["outcome_id"], replay["outcome_id"])
        self.assertTrue(replay["replayed"])
        loaded = self.outcomes.get(actor_id="alice", outcome_id=first["outcome_id"])
        self.assertEqual(loaded["outcome_sha256"], first["outcome_sha256"])
        with self.assertRaises(KeyError):
            self.outcomes.get(actor_id="mallory", outcome_id=first["outcome_id"])

    def test_comparison_can_report_regression_and_insufficient_data(self):
        baseline = {
            "evidence_status": "complete", "incomplete_subtasks": [],
            "failed_subtasks": [], "review_count": 2, "required_reviews": 2,
            "quality_gate_status": "awaiting_human_acceptance",
            "review_status": "unanimous_agreement",
        }
        regressed = dict(baseline)
        regressed["failed_subtasks"] = ["research"]
        regressed["review_count"] = 1
        regressed["quality_gate_status"] = "awaiting_additional_independent_review"
        category, _ = MissionRecoveryOutcomeStore._compare(baseline, regressed)
        self.assertEqual(category, "observed_regression")

        # Real incomplete snapshots can contain failed/incomplete subtasks.
        # Their regression signal must not be hidden by the evidence-complete gate.
        partial_failure = dict(baseline)
        partial_failure["evidence_status"] = "incomplete"
        partial_failure["failed_subtasks"] = ["research"]
        category, _ = MissionRecoveryOutcomeStore._compare(baseline, partial_failure)
        self.assertEqual(category, "observed_regression")

        # An incomplete baseline does not establish a positive improvement.
        incomplete_baseline = dict(baseline)
        incomplete_baseline["evidence_status"] = "incomplete"
        category, _ = MissionRecoveryOutcomeStore._compare(incomplete_baseline, baseline)
        self.assertEqual(category, "insufficient_data")

        incomplete_review = dict(baseline)
        incomplete_review["review_count"] = 1
        incomplete_review["quality_gate_status"] = "awaiting_additional_independent_review"
        category, _ = MissionRecoveryOutcomeStore._compare(incomplete_review, incomplete_review)
        self.assertEqual(category, "insufficient_data")

    def test_learning_report_is_bounded_descriptive_and_non_predictive(self):
        report = self.outcomes.learning_report(
            actor_id="alice", mission_id="review-mission", min_sample=3,
        )
        self.assertEqual(report["sample_count"], 0)
        self.assertEqual(report["confidence"], "insufficient_sample")
        self.assertEqual(report["interpretation"],
                         "descriptive_historical_observation_not_causal_or_predictive")
        self.assertEqual(report["policy_updates"], 0)
        with self.assertRaises(ValueError):
            self.outcomes.learning_report(
                actor_id="alice", mission_id="review-mission", min_sample=2,
            )

    def test_specialist_activity_reports_contributions_and_reviews_without_ranking(self):
        self.submit("security-reviewer", "agree", "activity-security-01")
        self.submit("qa-reviewer", "agree", "activity-qa-000001")
        report = self.outcomes.specialist_activity_report(
            actor_id="alice", mission_id="review-mission", min_sample=3,
        )
        by_id = {item["specialist_id"]: item for item in report["participants"]}
        self.assertIn("researcher", by_id)
        self.assertEqual(by_id["researcher"]["evidence_contributions"], 1)
        self.assertEqual(by_id["researcher"]["distinct_snapshots"], 1)
        self.assertEqual(report["independent_review_submission_count"], 2)
        self.assertEqual(report["interpretation"],
                         "recorded_participation_counts_not_quality_or_performance_scores")
        self.assertFalse(report["ranking"])
        self.assertEqual(report["automatic_assignment_changes"], 0)
        with self.assertRaises(ValueError):
            self.outcomes.specialist_activity_report(
                actor_id="alice", mission_id="review-mission", min_sample=2,
            )
        with self.assertRaises(PermissionError):
            denied = MissionRecoveryOutcomeStore(
                self.evidence, self.gate, authorize=lambda *args: False,
            )
            denied.specialist_activity_report(actor_id="alice", mission_id="review-mission")

    def test_specialist_execution_report_uses_authoritative_assignment_and_task_state(self):
        report = self.outcomes.specialist_execution_report(
            actor_id="alice", mission_id="review-mission", min_sample=3,
        )
        by_id = {item["specialist_id"]: item for item in report["participants"]}
        researcher = by_id["researcher"]
        self.assertEqual(researcher["assigned_subtasks"], 1)
        self.assertEqual(researcher["completed_subtasks"], 1)
        self.assertEqual(researcher["linked_task_attempts"], 1)
        self.assertEqual(researcher["succeeded_task_attempts"], 1)
        self.assertEqual(researcher["failed_task_attempts"], 0)
        self.assertEqual(report["terminal_task_attempt_count"], 1)
        self.assertEqual(report["confidence"], "insufficient_sample")
        self.assertEqual(
            report["interpretation"],
            "authoritative_assignment_and_workflow_state_counts_not_quality_scores",
        )
        self.assertFalse(report["ranking"])
        self.assertFalse(report["automatic_reassignment"])
        self.assertEqual(report["policy_updates"], 0)

        denied = MissionRecoveryOutcomeStore(
            self.evidence, self.gate, authorize=lambda *args: False,
        )
        with self.assertRaises(PermissionError):
            denied.specialist_execution_report(
                actor_id="alice", mission_id="review-mission",
            )
        with self.assertRaises(ValueError):
            self.outcomes.specialist_execution_report(
                actor_id="alice", mission_id="review-mission", min_sample=2,
            )

    def test_specialist_capability_coverage_uses_explicit_requirements_and_registry(self):
        self.missions.create(
            mission_id="capability-mission", plan_id="capability-plan",
            owner_id="alice", plan={"subtasks": [
                {
                    "subtask_id": "research-task", "executor_agent_id": "researcher",
                    "dependencies": [], "acceptance_criteria": ["research accurately"],
                    "required_capabilities": ["research", "citation-management"],
                },
                {
                    "subtask_id": "review-task", "executor_agent_id": "missing-agent",
                    "dependencies": [], "acceptance_criteria": ["review securely"],
                    "required_capabilities": ["security-review"],
                },
            ]},
        )
        coordinator = SpecialistAgentCoordinator(
            self.runtime, str(self.tmp.name) + "/agents.sqlite3",
            [SpecialistAgent(
                agent_id="researcher", name="Researcher",
                capabilities=frozenset({"research", "web-search"}),
                action="emit", enabled=True,
            )],
            authorize=lambda actor, action, resource: (
                actor == "alice" and action in {"agent:read"}
            ),
        )
        outcomes = MissionRecoveryOutcomeStore(
            self.evidence, self.gate,
            authorize=lambda actor, action, mission: (
                actor == "alice" and action == "mission:recovery:outcome:read"
            ),
            specialist_coordinator=coordinator,
        )
        report = outcomes.specialist_capability_coverage_report(
            actor_id="alice", mission_id="capability-mission",
        )
        self.assertEqual(report["required_capability_count"], 3)
        self.assertEqual(report["covered_capability_count"], 1)
        self.assertEqual(report["missing_capability_count"], 2)
        self.assertAlmostEqual(report["coverage_ratio"], 1 / 3)
        rows = {item["subtask_id"]: item for item in report["subtasks"]}
        self.assertEqual(rows["research-task"]["status"], "capability_gap")
        self.assertEqual(
            rows["research-task"]["missing_capabilities"], ("citation-management",),
        )
        self.assertEqual(rows["missing-agent-task"]["status"], "specialist_unavailable") if "missing-agent-task" in rows else self.assertEqual(
            rows["review-task"]["status"], "specialist_unavailable",
        )
        self.assertFalse(rows["research-task"]["declaration_is_verified_competence"])
        self.assertFalse(report["automatic_rerouting"])
        self.assertFalse(report["automatic_reassignment"])

        denied = MissionRecoveryOutcomeStore(
            self.evidence, self.gate, authorize=lambda *args: False,
            specialist_coordinator=coordinator,
        )
        with self.assertRaises(PermissionError):
            denied.specialist_capability_coverage_report(
                actor_id="alice", mission_id="capability-mission",
            )

    def test_same_or_older_snapshot_is_rejected(self):
        with self.assertRaises(ValueError):
            self.outcomes.record(
                actor_id="alice", before_snapshot_id=self.snapshot_id,
                after_snapshot_id=self.snapshot_id,
                idempotency_key="outcome-same-0001",
            )

    def test_cross_mission_comparison_is_rejected(self):
        self.missions.create(
            mission_id="other-outcome-mission", plan_id="other-outcome-plan",
            owner_id="alice", plan={"subtasks": [{
                "subtask_id": "other", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["other work"],
            }]},
        )
        other = self.evidence.capture(
            actor_id="alice", mission_id="other-outcome-mission",
            idempotency_key="outcome-other-snapshot",
        )
        with self.assertRaises(MissionRecoveryOutcomeConflict):
            self.outcomes.record(
                actor_id="alice", before_snapshot_id=self.snapshot_id,
                after_snapshot_id=other["snapshot_id"],
                idempotency_key="outcome-cross-mission-01",
            )

    def test_append_only_and_authorization(self):
        before = self.snapshot_id
        after = self.later_snapshot("outcome-after-0003")
        result = self.outcomes.record(
            actor_id="alice", before_snapshot_id=before,
            after_snapshot_id=after["snapshot_id"],
            idempotency_key="outcome-append-0001",
        )
        with self.assertRaises(sqlite3.IntegrityError):
            with self.outcomes._connect() as db:
                db.execute("DELETE FROM mission_recovery_outcomes WHERE outcome_id=?",
                           (result["outcome_id"],))
        denied = MissionRecoveryOutcomeStore(
            self.evidence, self.gate, authorize=lambda *args: False,
        )
        with self.assertRaises(PermissionError):
            denied.get(actor_id="alice", outcome_id=result["outcome_id"])


if __name__ == "__main__":
    unittest.main()
