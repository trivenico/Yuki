"""Crash-recovery and safety tests for recurring workflow dispatch."""
import tempfile
import unittest
from datetime import date, datetime, time, timezone
from pathlib import Path

from automation.recurrence import RecurrenceRule
from automation.recurring_automation_store import RecurringAutomationStore
from automation.recurring_dispatcher import RecurringTaskDispatcher
from automation.workflow_store import WorkflowRunStore
from core.owner_erasure_fence import OwnerErasureFence


class RecurringTaskDispatcherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.fence = OwnerErasureFence(root / "erasure.sqlite3")
        self.recurring = RecurringAutomationStore(root / "recurring.sqlite3", erasure_fence=self.fence)
        self.workflows = WorkflowRunStore(str(root / "workflows.sqlite3"))
        self.rule = RecurrenceRule(frequency="daily", start_date=date(2026, 1, 1), local_time=time(9), timezone_name="UTC")
        self.now = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
        self.due = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
        self.definition = [{"name": "review", "action": "emit", "argument": "Review the daily status", "requires_approval": True}]

    def _schedule(self, definition=None):
        return self.recurring.create(owner_id="alice", name="Daily review", rule=self.rule, now=self.now, workflow_definition=definition)

    def _materialize(self):
        return self.recurring.materialize_due(owner_id="alice", now=self.due)[0]

    def test_dispatch_creates_owner_scoped_approval_gated_run(self):
        self._schedule(self.definition)
        occurrence = self._materialize()
        results = RecurringTaskDispatcher(self.recurring, self.workflows).run_once(owner_id="alice")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].state, "enqueued")
        runs = self.workflows.list_runs(owner_id="alice", state="queued")
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0].definition, self.definition)
        self.assertTrue(runs[0].definition[0]["requires_approval"])
        self.assertEqual(runs[0].idempotency_key, "recurring:" + occurrence.occurrence_id)
        self.assertEqual(self.recurring.list_pending_occurrences(owner_id="alice"), [])

    def test_retry_after_queue_commit_before_ack_reuses_same_run(self):
        self._schedule(self.definition)
        occurrence = self._materialize()
        original = self.recurring.mark_enqueued
        calls = {"count": 0}
        def fail_once(**kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated_acknowledgement_crash")
            return original(**kwargs)
        self.recurring.mark_enqueued = fail_once
        dispatcher = RecurringTaskDispatcher(self.recurring, self.workflows)
        first = dispatcher.run_once(owner_id="alice")
        self.assertEqual(first[0].state, "retryable_failure")
        self.assertEqual(len(self.workflows.list_runs(owner_id="alice", state="queued")), 1)
        self.assertEqual(self.recurring.list_pending_occurrences(owner_id="alice")[0].occurrence_id, occurrence.occurrence_id)
        self.recurring.mark_enqueued = original
        second = dispatcher.run_once(owner_id="alice")
        self.assertEqual(second[0].state, "enqueued")
        runs = self.workflows.list_runs(owner_id="alice", state="queued")
        self.assertEqual(len(runs), 1)
        self.assertEqual(second[0].workflow_run_id, runs[0].run_id)

    def test_missing_definition_stays_pending_and_never_creates_run(self):
        self._schedule()
        self._materialize()
        results = RecurringTaskDispatcher(self.recurring, self.workflows).run_once(owner_id="alice")
        self.assertEqual(results[0].state, "blocked_configuration")
        self.assertEqual(results[0].error_code, "workflow_definition_missing")
        self.assertEqual(self.workflows.list_runs(owner_id="alice"), [])
        self.assertEqual(len(self.recurring.list_pending_occurrences(owner_id="alice")), 1)

    def test_dispatcher_blocks_legacy_schedule_without_per_run_approval(self):
        unsafe_definition = [{
            "name": "review", "action": "emit",
            "argument": "Run unattended", "requires_approval": False,
        }]
        self._schedule(unsafe_definition)
        self._materialize()
        results = RecurringTaskDispatcher(self.recurring, self.workflows).run_once(
            owner_id="alice",
        )
        self.assertEqual(results[0].state, "blocked_configuration")
        self.assertEqual(
            results[0].error_code, "recurring_workflow_approval_required",
        )
        self.assertEqual(self.workflows.list_runs(owner_id="alice"), [])
        self.assertEqual(len(self.recurring.list_pending_occurrences(owner_id="alice")), 1)

    def test_erasure_tombstone_blocks_dispatch_before_queue_creation(self):
        self._schedule(self.definition)
        self._materialize()
        self.fence.create_tombstone(owner_id="alice", request_id="erase-recurring")
        from core.owner_erasure_fence import OwnerErasureTombstoned
        with self.assertRaises(OwnerErasureTombstoned):
            RecurringTaskDispatcher(self.recurring, self.workflows).run_once(owner_id="alice")
        self.assertEqual(self.workflows.list_runs(owner_id="alice"), [])

    def test_tombstone_racing_after_schedule_read_blocks_workflow_creation(self):
        self._schedule(self.definition)
        self._materialize()
        original_get = self.recurring.get
        def tombstone_after_read(**kwargs):
            schedule = original_get(**kwargs)
            self.fence.create_tombstone(owner_id="alice", request_id="erase-after-read")
            return schedule
        self.recurring.get = tombstone_after_read
        results = RecurringTaskDispatcher(self.recurring, self.workflows).run_once(owner_id="alice")
        self.assertEqual(results[0].state, "retryable_failure")
        self.assertEqual(results[0].error_code, "OwnerErasureTombstoned")
        self.assertEqual(self.workflows.list_runs(owner_id="alice"), [])

    def test_authority_is_rechecked_before_each_occurrence(self):
        self._schedule(self.definition)
        self._schedule(self.definition)
        occurrences = self.recurring.materialize_due(owner_id="alice", now=self.due)
        self.assertEqual(len(occurrences), 2)
        checks = iter([None, PermissionError("owner_revoked")])
        def authorize_each():
            result = next(checks)
            if isinstance(result, Exception):
                raise result
        dispatcher = RecurringTaskDispatcher(self.recurring, self.workflows)
        with self.assertRaisesRegex(PermissionError, "owner_revoked"):
            dispatcher.run_once(owner_id="alice", before_dispatch=authorize_each)
        self.assertEqual(len(self.workflows.list_runs(owner_id="alice", state="queued")), 1)
        self.assertEqual(len(self.recurring.list_pending_occurrences(owner_id="alice")), 1)

    def test_limit_is_bounded(self):
        with self.assertRaises(ValueError):
            RecurringTaskDispatcher(self.recurring, self.workflows).run_once(owner_id="alice", limit=0)


if __name__ == "__main__":
    unittest.main()