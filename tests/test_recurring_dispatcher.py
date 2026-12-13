import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from automation.recurrence import RecurrenceRule
from automation.recurring_dispatcher import RecurringTaskDispatcher
from automation.recurring_job_store import RecurringJobStore
from automation.workflow_store import WorkflowRunStore


class RecurringTaskDispatcherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.recurring = RecurringJobStore(root / "recurring.sqlite3")
        self.workflows = WorkflowRunStore(str(root / "workflows.sqlite3"))
        self.created_at = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
        self.due_at = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
        self.definition = [{
            "name": "review", "action": "emit",
            "argument": "Review the daily status", "requires_approval": True,
        }]
        self.job = self.recurring.create(
            name="Daily review",
            rule=RecurrenceRule(
                frequency="daily", start_date=date(2026, 1, 1),
                local_time=time(9), timezone_name="UTC",
            ),
            workflow_definition=self.definition,
            now=self.created_at,
        )
        self.dispatcher = RecurringTaskDispatcher(self.recurring, self.workflows)

    def test_dispatch_creates_queued_approval_gated_workflow(self):
        results = self.dispatcher.run_once(
            worker_id="scheduler-a", now=self.due_at, lease_seconds=60
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].state, "dispatched")
        runs = self.workflows.list_runs(state="queued")
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].definition, self.definition)
        self.assertTrue(runs[0].definition[0]["requires_approval"])
        self.assertEqual(runs[0].idempotency_key, "recurring:" + self.job.job_id + ":" + self.job.next_run_at)

    def test_retry_after_create_before_ack_reuses_same_workflow_run(self):
        original = self.recurring.mark_dispatched
        calls = {"count": 0}

        def fail_once(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated_acknowledgement_crash")
            return original(*args, **kwargs)

        self.recurring.mark_dispatched = fail_once
        first = self.dispatcher.run_once(
            worker_id="scheduler-a", now=self.due_at, lease_seconds=5
        )
        self.assertEqual(first[0].state, "retryable_failure")
        self.assertEqual(len(self.workflows.list_runs(state="queued")), 1)

        self.recurring.mark_dispatched = original
        second = self.dispatcher.run_once(
            worker_id="scheduler-b", now=self.due_at + timedelta(seconds=6),
            lease_seconds=60,
        )
        self.assertEqual(second[0].state, "dispatched")
        self.assertEqual(len(self.workflows.list_runs(state="queued")), 1)
        self.assertEqual(second[0].workflow_run_id, self.workflows.list_runs(state="queued")[0].run_id)


if __name__ == "__main__":
    unittest.main()
