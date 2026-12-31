"""Authorization, bounds and lifecycle tests for recurring maintenance."""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from pathlib import Path
import tempfile
import unittest

from automation.recurrence import RecurrenceRule
from automation.recurring_automation_store import RecurringAutomationStore
from automation.recurring_automation_worker import (
    RecurringAutomationWorker,
    RecurringAutomationWorkerError,
)
from automation.recurring_dispatcher import RecurringTaskDispatcher
from automation.workflow_store import WorkflowRunStore
from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned


class RecurringAutomationWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.fence = OwnerErasureFence(root / "erasure.sqlite3")
        self.store = RecurringAutomationStore(
            root / "recurring.sqlite3", erasure_fence=self.fence,
        )
        self.workflows = WorkflowRunStore(str(root / "workflows.sqlite3"))
        self.dispatcher = RecurringTaskDispatcher(self.store, self.workflows)
        self.rule = RecurrenceRule(
            frequency="daily", start_date=date(2026, 1, 1),
            local_time=time(9), timezone_name="UTC",
        )
        self.definition = [{
            "name": "review", "action": "emit",
            "argument": "Review the scheduled status",
            "requires_approval": True,
        }]
        self.store.create(
            owner_id="alice", name="Daily review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
            workflow_definition=self.definition,
        )

    def worker(self, **kwargs):
        return RecurringAutomationWorker(
            self.store, self.dispatcher,
            owner_authorizer=lambda owner: owner in {"alice", "bob"},
            **kwargs,
        )

    def test_explicit_run_materializes_and_enqueues_approval_gated_work(self):
        # Keep this historical fixture deterministic as wall-clock time advances.
        worker = self.worker(max_catch_up_per_schedule=1)
        result = worker.run_once(["alice", "alice"])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].owner_id, "alice")
        self.assertEqual(result[0].materialized_count, 1)
        self.assertEqual([item.state for item in result[0].dispatch_results], ["enqueued"])
        runs = self.workflows.list_runs(owner_id="alice", state="queued")
        self.assertEqual(len(runs), 1)
        self.assertTrue(runs[0].definition[0]["requires_approval"])

    def test_denied_owner_is_rejected_before_store_access(self):
        worker = self.worker()
        with self.assertRaisesRegex(RecurringAutomationWorkerError, "owner_not_authorized"):
            worker.run_once(["mallory"])
        self.assertEqual(self.workflows.list_runs(owner_id="alice"), [])

    def test_owner_source_is_not_implicitly_discovered(self):
        worker = self.worker()
        with self.assertRaises(TypeError):
            worker.run_once("alice")

    def test_owner_authorization_is_rechecked_before_dispatch(self):
        decisions = iter([True, False])
        worker = RecurringAutomationWorker(
            self.store, self.dispatcher,
            owner_authorizer=lambda owner: next(decisions),
        )
        with self.assertRaisesRegex(RecurringAutomationWorkerError, "owner_not_authorized"):
            worker.run_once(["alice"])
        self.assertEqual(len(self.store.list_pending_occurrences(owner_id="alice")), 1)
        self.assertEqual(self.workflows.list_runs(owner_id="alice"), [])

    def test_cancellation_is_checked_before_side_effects(self):
        worker = self.worker()
        with self.assertRaisesRegex(RecurringAutomationWorkerError, "maintenance_cancelled"):
            worker.run_once(["alice"], should_continue=lambda: False)
        self.assertEqual(self.store.list_pending_occurrences(owner_id="alice"), [])
        self.assertEqual(self.workflows.list_runs(owner_id="alice"), [])

    def test_cancellation_after_materialization_leaves_durable_outbox(self):
        # Bound catch-up to one occurrence so this assertion is independent
        # of wall-clock drift from the historical fixture date.
        worker = self.worker(max_catch_up_per_schedule=1)
        checks = iter([True, True, False])
        with self.assertRaisesRegex(RecurringAutomationWorkerError, "maintenance_cancelled"):
            worker.run_once(["alice"], should_continue=lambda: next(checks))
        pending = self.store.list_pending_occurrences(owner_id="alice")
        self.assertEqual(len(pending), 1)
        self.assertEqual(self.workflows.list_runs(owner_id="alice"), [])

    def test_tombstoned_owner_cannot_be_materialized_or_dispatched(self):
        self.fence.create_tombstone(owner_id="alice", request_id="erase-recurring-worker")
        worker = self.worker()
        with self.assertRaises(OwnerErasureTombstoned):
            worker.run_once(["alice"])
        self.assertEqual(self.workflows.list_runs(owner_id="alice"), [])

    def test_bounds_and_close_are_enforced(self):
        with self.assertRaises(ValueError):
            self.worker(max_owners_per_run=True)
        worker = self.worker(max_owners_per_run=1)
        with self.assertRaisesRegex(RecurringAutomationWorkerError, "owner_batch_limit_exceeded"):
            worker.run_once(["alice", "bob"])
        worker.close()
        with self.assertRaisesRegex(RecurringAutomationWorkerError, "worker_closed"):
            worker.run_once(["alice"])


if __name__ == "__main__":
    unittest.main()
