import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.recurring_job_store import RecurringJobStore


class RecurringReliabilityReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [100_000]
        self.actor = SimpleNamespace(user_id="reliability-owner")
        self.workspace = "ws-" + "r" * 24
        self.allowed = True
        self.authorize = lambda actor, action, workspace: (
            self.allowed and actor is self.actor and workspace == self.workspace
            and action in {"automation:read", "automation:manage", "automation:run"}
        )
        self.store = RecurringJobStore(
            str(Path(self.temp.name) / "recurring.db"), authorize=self.authorize,
            allowed_task_types={"research.brief"}, clock=lambda: self.now[0],
        )
        self.schedule = self.store.create_schedule(
            actor=self.actor, workspace_id=self.workspace, task_type="research.brief",
            input_data={"topic": "reliability"}, interval_seconds=3600,
            first_run_at=self.now[0] + 60, idempotency_key="reliability-schedule",
        )

    def _run(self, status, outcome="none"):
        self.now[0] += 3600
        occurrence = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace,
        )[0]
        if status == "succeeded":
            self.store.finish(
                actor=self.actor, workspace_id=self.workspace,
                occurrence_id=occurrence.occurrence_id, lease_token=occurrence.lease_token,
                status=status, result_bytes=b"ok",
            )
        else:
            self.store.finish(
                actor=self.actor, workspace_id=self.workspace,
                occurrence_id=occurrence.occurrence_id, lease_token=occurrence.lease_token,
                status="failed", outcome_category=outcome,
            )

    def test_report_uses_rolling_window_and_separates_policy_denials(self):
        for status, outcome in [
            ("succeeded", "none"), ("succeeded", "none"),
            ("succeeded", "none"), ("succeeded", "none"),
            ("failed", "handler_failed"), ("failed", "policy_denied"),
        ]:
            self._run(status, outcome)
        report = self.store.reliability_report(
            actor=self.actor, workspace_id=self.workspace,
        )
        overall = report["overall"]
        self.assertEqual(overall["attempted"], 5)
        self.assertEqual(overall["succeeded"], 4)
        self.assertEqual(overall["failed"], 1)
        self.assertEqual(overall["policy_denied"], 1)
        self.assertEqual(overall["success_rate_percent"], 80.0)
        self.assertEqual(overall["confidence"], "usable")
        self.assertLess(overall["reliability_score"], 80.0)
        self.assertEqual(len(report["schedules"]), 1)
        self.assertEqual(report["schedules"][0]["schedule_id"], self.schedule["schedule_id"])

    def test_small_samples_are_not_presented_as_reliable_scores(self):
        self._run("succeeded")
        report = self.store.reliability_report(
            actor=self.actor, workspace_id=self.workspace, min_sample=5,
        )
        self.assertEqual(report["overall"]["confidence"], "insufficient_data")
        self.assertEqual(report["overall"]["attempted"], 1)
        self.assertIsNotNone(report["overall"]["reliability_score"])

    def test_report_validates_bounds_and_workspace_authorization(self):
        with self.assertRaises(ValueError):
            self.store.reliability_report(
                actor=self.actor, workspace_id=self.workspace, window_days=31,
            )
        self.allowed = False
        with self.assertRaises(PermissionError):
            self.store.reliability_report(actor=self.actor, workspace_id=self.workspace)


if __name__ == "__main__":
    unittest.main()
