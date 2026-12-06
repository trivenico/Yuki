import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.recurring_job_store import RecurringJobStore


class RecurringDurationAnomalyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [2_000_000]
        self.actor = SimpleNamespace(user_id="duration-owner")
        self.workspace = "ws-" + "d" * 24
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
            input_data={}, interval_seconds=3600, first_run_at=self.now[0] + 60,
            idempotency_key="duration-schedule",
        )

    def _record(self, index, finished_at, duration, *, outcome="none"):
        with self.store._connect() as db:
            db.execute("""INSERT INTO recurring_occurrences
                (occurrence_id,schedule_id,workspace_id,scheduled_for,status,attempt,
                 started_at,heartbeat_at,finished_at,outcome_category)
                VALUES(?,?,?,?, 'succeeded',1,?,?,?,?)""",
                (f"{index:032x}", self.schedule["schedule_id"], self.workspace,
                 index, finished_at - duration, finished_at - duration,
                 finished_at, outcome))

    def test_detects_recent_slow_runs_against_non_overlapping_median_mad_baseline(self):
        baseline_finish = self.now[0] - 500_000
        for i in range(6):
            self._record(i + 1, baseline_finish + i, 60)
        recent_finish = self.now[0] - 100
        self._record(20, recent_finish, 60)
        self._record(21, recent_finish + 1, 120)
        report = self.store.duration_anomaly_report(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual(report["evaluated_schedules"], 1)
        self.assertEqual(len(report["anomalies"]), 1)
        anomaly = report["anomalies"][0]
        self.assertEqual(anomaly["anomalous_runs"], 1)
        self.assertEqual(anomaly["baseline_median_seconds"], 60.0)
        self.assertEqual(anomaly["anomaly_threshold_seconds"], 91.0)
        self.assertEqual(report["automatic_actions_taken"], 0)

    def test_policy_denials_and_small_baselines_do_not_pollute_detection(self):
        self._record(1, self.now[0] - 500_000, 60)
        self._record(2, self.now[0] - 500_001, 60)
        self._record(3, self.now[0] - 500_002, 60)
        self._record(4, self.now[0] - 500_003, 60)
        self._record(5, self.now[0] - 500_004, 60, outcome="policy_denied")
        report = self.store.duration_anomaly_report(
            actor=self.actor, workspace_id=self.workspace, min_sample=5,
        )
        self.assertEqual(report["evaluated_schedules"], 0)
        self.assertEqual(report["insufficient_baseline_schedules"], 1)
        self.assertEqual(report["anomalies"], [])

    def test_bounds_and_workspace_authorization(self):
        with self.assertRaises(ValueError):
            self.store.duration_anomaly_report(
                actor=self.actor, workspace_id=self.workspace, baseline_days=6,
            )
        self.allowed = False
        with self.assertRaises(PermissionError):
            self.store.duration_anomaly_report(
                actor=self.actor, workspace_id=self.workspace,
            )


if __name__ == "__main__":
    unittest.main()
