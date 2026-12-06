import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.recurring_job_store import RecurringJobStore


class RecurringFailurePatternTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [3_000_000]
        self.actor = SimpleNamespace(user_id="failure-owner")
        self.workspace = "ws-" + "f" * 24
        self.allowed = True
        self.store = RecurringJobStore(
            str(Path(self.temp.name) / "recurring.db"),
            authorize=lambda actor, action, workspace: (
                self.allowed and actor is self.actor and workspace == self.workspace
                and action in {"automation:read", "automation:manage"}
            ),
            allowed_task_types={"research.brief"}, clock=lambda: self.now[0],
        )
        self.schedule = self.store.create_schedule(
            actor=self.actor, workspace_id=self.workspace, task_type="research.brief",
            input_data={"private": "must-not-appear"}, interval_seconds=3600,
            first_run_at=self.now[0] + 60, idempotency_key="failure-schedule",
        )

    def _record(self, index, category, *, status="failed", workspace=None, finished=None, schedule_id=None):
        finished = self.now[0] - index if finished is None else finished
        with self.store._connect() as db:
            db.execute("""INSERT INTO recurring_occurrences
                (occurrence_id,schedule_id,workspace_id,scheduled_for,status,attempt,
                 started_at,heartbeat_at,finished_at,outcome_category)
                VALUES(?,?,?,?,?,1,?,?,?,?)""",
                (f"{index:032x}", schedule_id or self.schedule["schedule_id"],
                 workspace or self.workspace, index, status, finished - 5,
                 finished - 5, finished, category))

    def test_repeated_failure_categories_return_safe_recommendations(self):
        for i in range(1, 4):
            self._record(i, "handler_failed")
        self._record(10, "deadline_exceeded")
        self._record(11, "policy_denied")
        second = self.store.create_schedule(
            actor=self.actor, workspace_id=self.workspace, task_type="research.brief",
            input_data={"topic": "second"}, interval_seconds=7200,
            first_run_at=self.now[0] + 120, idempotency_key="failure-schedule-2",
        )
        self._record(4, "handler_failed", schedule_id=second["schedule_id"])
        report = self.store.failure_pattern_report(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual(report["category_totals"][0]["outcome_category"], "handler_failed")
        self.assertEqual(report["category_totals"][0]["occurrences"], 4)
        self.assertEqual(report["category_totals"][0]["affected_schedules"], 2)
        self.assertTrue(report["daily_trend"])
        handler_trend = next(row for row in report["daily_trend"]
                             if row["outcome_category"] == "handler_failed")
        self.assertEqual(handler_trend["affected_schedules"], 2)
        self.assertEqual(report["category_totals"][1]["outcome_category"], "deadline_exceeded")
        self.assertEqual(report["category_totals"][1]["occurrences"], 1)
        self.assertEqual(report["category_totals"][2]["outcome_category"], "policy_denied")
        self.assertEqual(report["category_totals"][2]["occurrences"], 1)
        self.assertEqual(len(report["repeated_patterns"]), 1)
        pattern = report["repeated_patterns"][0]
        self.assertEqual(pattern["outcome_category"], "handler_failed")
        self.assertEqual(pattern["severity"], "medium")
        self.assertIn("idempotency", pattern["recommendation"])
        self.assertNotIn("private", str(report))
        self.assertNotIn("input_data", str(report))
        self.assertEqual(report["automatic_actions_taken"], 0)

    def test_window_minimum_and_workspace_isolation(self):
        self._record(1, "handler_failed", workspace="ws-" + "x" * 24)
        self._record(2, "handler_failed", finished=self.now[0] - 40 * 86400)
        report = self.store.failure_pattern_report(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual(report["category_totals"], ())
        with self.assertRaises(ValueError):
            self.store.failure_pattern_report(
                actor=self.actor, workspace_id=self.workspace, window_days=31,
            )
        with self.assertRaises(ValueError):
            self.store.failure_pattern_report(
                actor=self.actor, workspace_id=self.workspace, min_occurrences=1,
            )

    def test_feedback_is_append_only_idempotent_and_bound_to_evidence(self):
        for index in (1, 2):
            self._record(index, "handler_failed")
        first = self.store.record_recommendation_feedback(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.schedule["schedule_id"], outcome_category="handler_failed",
            outcome="accepted", idempotency_key="feedback-key-0001",
        )
        replay = self.store.record_recommendation_feedback(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.schedule["schedule_id"], outcome_category="handler_failed",
            outcome="accepted", idempotency_key="feedback-key-0001",
        )
        self.assertEqual(first["event_id"], replay["event_id"])
        self.assertEqual(first["pattern_id"], replay["pattern_id"])
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        report = self.store.recommendation_feedback_report(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual(report["totals"], {"accepted": 1})
        self.assertEqual(report["interpretation"], "operator_feedback_not_verified_effectiveness")
        with self.assertRaises(Exception):
            self.store.record_recommendation_feedback(
                actor=self.actor, workspace_id=self.workspace,
                schedule_id=self.schedule["schedule_id"], outcome_category="handler_failed",
                outcome="rejected", idempotency_key="feedback-key-0001",
            )
        with self.assertRaises(Exception):
            self.store.record_recommendation_feedback(
                actor=self.actor, workspace_id=self.workspace,
                schedule_id=self.schedule["schedule_id"], outcome_category="deadline_exceeded",
                outcome="accepted", idempotency_key="feedback-key-0002",
            )
        with self.store._connect() as db:
            with self.assertRaises(Exception):
                db.execute("UPDATE recurring_recommendation_feedback SET outcome='rejected'")
            with self.assertRaises(Exception):
                db.execute("DELETE FROM recurring_recommendation_feedback")

    def test_verified_remediation_requires_host_evidence_and_reports_observational_change(self):
        for index in (1, 2):
            self._record(index, "handler_failed")
        for index in (50, 51, 52):
            self._record(index, "none", status="succeeded")
        with self.assertRaises(PermissionError):
            self.store.record_verified_remediation(
                actor=self.actor, workspace_id=self.workspace,
                schedule_id=self.schedule["schedule_id"], outcome_category="handler_failed",
                evidence_reference="change-12345678", idempotency_key="remediate-0001",
            )
        seen = []
        self.store._verify_remediation = lambda *args: seen.append(args) or True
        result = self.store.record_verified_remediation(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.schedule["schedule_id"], outcome_category="handler_failed",
            evidence_reference="change-12345678", idempotency_key="remediate-0001",
        )
        self.assertFalse(result["replayed"])
        self.assertEqual(len(seen), 1)
        pending = self.store.remediation_effectiveness_report(
            actor=self.actor, workspace_id=self.workspace, min_sample=3, window_days=1,
        )
        self.assertEqual(pending["remediations"][0]["assessment"], "insufficient_data")
        self.now[0] += 86400
        for index, offset in zip((60, 61, 62), (10, 20, 30)):
            self._record(index, "none", status="succeeded", finished=result["verified_at"] + offset)
        report = self.store.remediation_effectiveness_report(
            actor=self.actor, workspace_id=self.workspace, min_sample=3, window_days=1,
        )
        self.assertEqual(len(report["remediations"]), 1)
        row = report["remediations"][0]
        self.assertEqual(row["before"]["attempted"], 5)
        self.assertEqual(row["after"]["attempted"], 3)
        self.assertEqual(row["assessment"], "observed_improvement")
        self.assertFalse(row["causal_claim"])
        self.assertEqual(report["automatic_actions_taken"], 0)
        replay = self.store.record_verified_remediation(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.schedule["schedule_id"], outcome_category="handler_failed",
            evidence_reference="change-12345678", idempotency_key="remediate-0001",
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["event_id"], result["event_id"])

    def test_recommendation_lifecycle_joins_feedback_verified_remediation_and_outcome(self):
        for index in (1, 2):
            self._record(index, "handler_failed")
        feedback = self.store.record_recommendation_feedback(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.schedule["schedule_id"], outcome_category="handler_failed",
            outcome="accepted", idempotency_key="lifecycle-feedback-01",
        )
        report = self.store.recommendation_lifecycle_report(
            actor=self.actor, workspace_id=self.workspace, window_days=1,
        )
        row = next(item for item in report["patterns"] if item["pattern_id"] == feedback["pattern_id"])
        self.assertEqual(row["lifecycle_stage"], "operator_accepted_awaiting_verified_remediation")
        self.now[0] += 1
        self.store.record_recommendation_feedback(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.schedule["schedule_id"], outcome_category="handler_failed",
            outcome="rejected", idempotency_key="lifecycle-feedback-02",
        )
        report = self.store.recommendation_lifecycle_report(
            actor=self.actor, workspace_id=self.workspace, window_days=1,
        )
        row = next(item for item in report["patterns"] if item["pattern_id"] == feedback["pattern_id"])
        self.assertEqual(row["lifecycle_stage"], "operator_rejected")
        self.store._verify_remediation = lambda *args: True
        remediation = self.store.record_verified_remediation(
            actor=self.actor, workspace_id=self.workspace,
            schedule_id=self.schedule["schedule_id"], outcome_category="handler_failed",
            evidence_reference="change-87654321", idempotency_key="lifecycle-remediate-01",
        )
        report = self.store.recommendation_lifecycle_report(
            actor=self.actor, workspace_id=self.workspace, window_days=1, min_sample=3,
        )
        row = next(item for item in report["patterns"] if item["pattern_id"] == remediation["pattern_id"])
        self.assertTrue(row["verified_remediation"])
        self.assertEqual(row["lifecycle_stage"], "verified_remediation_outcome_pending")
        self.assertEqual(report["automatic_actions_taken"], 0)

    def test_authorization_fails_closed(self):
        self.allowed = False
        with self.assertRaises(PermissionError):
            self.store.failure_pattern_report(
                actor=self.actor, workspace_id=self.workspace,
            )


if __name__ == "__main__":
    unittest.main()
