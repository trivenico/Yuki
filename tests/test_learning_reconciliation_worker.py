"""Regression tests for the bounded learning reconciliation worker."""
from __future__ import annotations

import unittest

from automation.learning_reconciliation import (
    LearningReconciliationWorker,
    LearningReconciliationWorkerError,
)


class LearningReconciliationWorkerTests(unittest.TestCase):
    def test_runs_once_for_unique_explicit_owners(self):
        class Runtime:
            def __init__(self):
                self.calls = []
            def reconcile_learning_events(self, *, actor_id, limit):
                self.calls.append((actor_id, limit))
                return {"scanned": 2, "recorded": 1, "skipped": 1, "last_event_id": 8}

        runtime = Runtime()
        worker = LearningReconciliationWorker(runtime, owner_authorizer=lambda owner: owner in {"alice", "bob"})
        result = worker.run_once(["alice", "alice", "bob"], batch_size=10)
        self.assertEqual(result, {"owners": 2, "scanned": 4, "recorded": 2, "skipped": 2})
        self.assertEqual(runtime.calls, [("alice", 10), ("bob", 10)])

    def test_rejects_unbounded_owner_batches_and_invalid_inputs(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                return {"scanned": 0, "recorded": 0, "skipped": 0, "last_event_id": 0}

        worker = LearningReconciliationWorker(Runtime(), owner_authorizer=lambda owner: owner == "alice", max_owners_per_run=1)
        with self.assertRaisesRegex(LearningReconciliationWorkerError, "owner_batch_limit"):
            worker.run_once(["alice", "bob"])
        with self.assertRaises(ValueError):
            worker.run_once(["alice"], batch_size=101)
        with self.assertRaises(TypeError):
            worker.run_once("alice")

    def test_failure_propagates_as_supervisor_visible_error(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                raise OSError("ledger unavailable")

        worker = LearningReconciliationWorker(Runtime(), owner_authorizer=lambda owner: owner == "private-owner-identifier")
        with self.assertRaisesRegex(LearningReconciliationWorkerError, "owner_reconciliation_failed") as raised:
            worker.run_once(["private-owner-identifier"])
        self.assertNotIn("private-owner-identifier", str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)

    def test_invalid_worker_result_fails_closed(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                return {"scanned": -1, "recorded": 0, "skipped": 0, "last_event_id": 0}

        worker = LearningReconciliationWorker(Runtime(), owner_authorizer=lambda owner: owner == "alice")
        with self.assertRaisesRegex(LearningReconciliationWorkerError, "count_invalid"):
            worker.run_once(["alice"])


    def test_owner_authorization_is_required_and_fail_closed(self):
        class Runtime:
            def __init__(self):
                self.calls = 0
            def reconcile_learning_events(self, *, actor_id, limit):
                self.calls += 1
                return {"scanned": 0, "recorded": 0, "skipped": 0, "last_event_id": 0}

        runtime = Runtime()
        with self.assertRaises(TypeError):
            LearningReconciliationWorker(runtime)
        worker = LearningReconciliationWorker(
            runtime, owner_authorizer=lambda owner: owner == "alice",
        )
        with self.assertRaisesRegex(LearningReconciliationWorkerError, "owner_not_authorized"):
            worker.run_once(["bob"])
        self.assertEqual(runtime.calls, 0)


    def test_duplicate_owner_input_is_bounded(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                return {"scanned": 0, "recorded": 0, "skipped": 0, "last_event_id": 0}

        worker = LearningReconciliationWorker(
            Runtime(), owner_authorizer=lambda owner: owner == "alice",
            max_owners_per_run=1,
        )
        with self.assertRaisesRegex(LearningReconciliationWorkerError, "input_scan_limit"):
            worker.run_once(("alice" for _ in range(100)))

    def test_authorizer_exception_fails_closed(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                raise AssertionError("must not be called")

        def broken_authorizer(owner):
            raise OSError("private-owner-identifier identity service failure")

        worker = LearningReconciliationWorker(Runtime(), owner_authorizer=broken_authorizer)
        with self.assertRaisesRegex(LearningReconciliationWorkerError, "owner_authorization_failed") as raised:
            worker.run_once(["alice"])
        self.assertNotIn("private-owner-identifier", str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)


    def test_rejects_invalid_cursor_and_inconsistent_counts(self):
        class Runtime:
            def __init__(self, result):
                self.result = result
            def reconcile_learning_events(self, *, actor_id, limit):
                return self.result

        authorizer = lambda owner: owner == "alice"
        bad_cursor = LearningReconciliationWorker(
            Runtime({"scanned": 0, "recorded": 0, "skipped": 0, "last_event_id": -1}),
            owner_authorizer=authorizer,
        )
        with self.assertRaisesRegex(LearningReconciliationWorkerError, "cursor_invalid"):
            bad_cursor.run_once(["alice"])
        inconsistent = LearningReconciliationWorker(
            Runtime({"scanned": 1, "recorded": 1, "skipped": 1, "last_event_id": 3}),
            owner_authorizer=authorizer,
        )
        with self.assertRaisesRegex(LearningReconciliationWorkerError, "counts_inconsistent"):
            inconsistent.run_once(["alice"])

    def test_close_prevents_future_runs(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                return {"scanned": 0, "recorded": 0, "skipped": 0, "last_event_id": 0}

        worker = LearningReconciliationWorker(Runtime(), owner_authorizer=lambda owner: owner == "alice")
        worker.close()
        self.assertTrue(worker.closed)
        with self.assertRaisesRegex(LearningReconciliationWorkerError, "worker_closed"):
            worker.run_once(["alice"])


    def test_cooperative_cancellation_stops_before_next_owner(self):
        class Runtime:
            def __init__(self):
                self.calls = []
            def reconcile_learning_events(self, *, actor_id, limit):
                self.calls.append(actor_id)
                return {"scanned": 1, "recorded": 1, "skipped": 0, "last_event_id": 1}

        runtime = Runtime()
        checks = iter((True, True, False))
        worker = LearningReconciliationWorker(
            runtime, owner_authorizer=lambda owner: owner in {"alice", "bob"},
        )
        with self.assertRaisesRegex(
            LearningReconciliationWorkerError, "reconciliation_cancelled",
        ):
            worker.run_once(
                ["alice", "bob"],
                should_continue=lambda: next(checks),
            )
        self.assertEqual(runtime.calls, ["alice"])

    def test_cancellation_check_failure_fails_closed(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                raise AssertionError("reconciliation must not start")

        def broken_check():
            raise OSError("private supervisor state")

        worker = LearningReconciliationWorker(
            Runtime(), owner_authorizer=lambda owner: True,
        )
        with self.assertRaisesRegex(
            LearningReconciliationWorkerError, "cancellation_check_failed",
        ) as raised:
            worker.run_once(["alice"], should_continue=broken_check)
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)



if __name__ == "__main__":
    unittest.main()
