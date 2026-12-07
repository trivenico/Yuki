import tempfile
import threading
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from automation.recurrence import RecurrenceRule
from automation.recurring_job_store import (
    RecurringJobConflict, RecurringJobStore,
)


class RecurringJobStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "recurring.sqlite3")
        self.store = RecurringJobStore(self.path)
        self.now = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
        self.rule = RecurrenceRule(
            frequency="daily", start_date=date(2026, 1, 1),
            local_time=time(9), timezone_name="UTC",
        )
        self.definition = [{
            "name": "daily-review", "action": "emit",
            "argument": "Review the daily status", "requires_approval": True,
        }]

    def create(self):
        return self.store.create(
            name="Daily review", rule=self.rule,
            workflow_definition=self.definition, now=self.now,
        )

    def test_create_persists_definition_and_next_run(self):
        job = self.create()
        self.assertTrue(job.enabled)
        self.assertEqual(job.version, 0)
        self.assertEqual(
            job.next_run_at, datetime(2026, 1, 1, 9, tzinfo=timezone.utc).isoformat()
        )
        reopened = RecurringJobStore(self.path).get(job.job_id)
        self.assertEqual(reopened, job)

    def test_claim_due_creates_stable_occurrence_and_advances_schedule(self):
        job = self.create()
        due = self.store.claim_due(worker_id="scheduler-a", now=self.now + timedelta(hours=2))
        self.assertEqual(len(due), 1)
        occurrence = due[0]
        self.assertEqual(occurrence.job_id, job.job_id)
        self.assertEqual(occurrence.state, "claimed")
        self.assertIn(job.job_id, occurrence.idempotency_key)
        self.assertEqual(
            self.store.get(job.job_id).next_run_at,
            datetime(2026, 1, 2, 9, tzinfo=timezone.utc).isoformat(),
        )

    def test_multiple_workers_cannot_claim_same_occurrence(self):
        self.create()
        barrier = threading.Barrier(8)
        results = []
        errors = []

        def claim(worker):
            try:
                barrier.wait(timeout=3)
                results.extend(self.store.claim_due(
                    worker_id=worker, now=self.now + timedelta(hours=2)
                ))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=claim, args=(f"worker-{i}",)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        self.assertEqual(len({item.occurrence_id for item in results}), 1)

    def test_expired_lease_reclaims_same_occurrence_identity(self):
        self.create()
        due = self.store.claim_due(
            worker_id="worker-a", now=self.now + timedelta(hours=2), lease_seconds=5
        )[0]
        reclaimed = self.store.claim_due(
            worker_id="worker-b", now=self.now + timedelta(hours=2, seconds=6)
        )[0]
        self.assertEqual(reclaimed.occurrence_id, due.occurrence_id)
        self.assertEqual(reclaimed.idempotency_key, due.idempotency_key)
        self.assertEqual(reclaimed.claimed_by, "worker-b")

    def test_mark_dispatched_requires_current_lease_owner(self):
        self.create()
        due = self.store.claim_due(worker_id="worker-a", now=self.now + timedelta(hours=2))[0]
        with self.assertRaises(RecurringJobConflict):
            self.store.mark_dispatched(due.occurrence_id, worker_id="worker-b")
        done = self.store.mark_dispatched(
            due.occurrence_id, worker_id="worker-a", now=self.now + timedelta(hours=2, seconds=1)
        )
        self.assertEqual(done.state, "dispatched")
        self.assertIsNone(done.claimed_by)

    def test_pause_resume_and_optimistic_version(self):
        job = self.create()
        paused = self.store.pause(job.job_id, expected_version=job.version, now=self.now)
        self.assertFalse(paused.enabled)
        self.assertEqual(self.store.claim_due(worker_id="worker", now=self.now + timedelta(days=2)), [])
        resumed = self.store.resume(paused.job_id, expected_version=paused.version, now=self.now)
        self.assertTrue(resumed.enabled)
        self.assertEqual(resumed.version, paused.version + 1)
        with self.assertRaises(RecurringJobConflict):
            self.store.pause(job.job_id, expected_version=job.version, now=self.now)

    def test_cancel_disables_schedule_and_cancels_unclaimed_occurrences(self):
        job = self.create()
        due = self.store.claim_due(worker_id="worker-a", now=self.now + timedelta(hours=2))[0]
        cancelled = self.store.cancel(job.job_id, expected_version=self.store.get(job.job_id).version, now=self.now + timedelta(hours=2))
        self.assertFalse(cancelled.enabled)
        self.assertEqual(self.store.list_occurrences(job.job_id)[0].state, "cancelled")
        self.assertEqual(
            self.store.claim_due(worker_id="worker-b", now=self.now + timedelta(days=2)), []
        )

    def test_catch_up_is_bounded_and_occurrences_are_unique(self):
        self.create()
        first = self.store.claim_due(
            worker_id="worker-a", now=self.now + timedelta(days=5), limit=2
        )
        self.assertEqual(len(first), 2)
        second = self.store.claim_due(
            worker_id="worker-b", now=self.now + timedelta(days=5), limit=2
        )
        self.assertEqual(len(second), 2)
        keys = [item.idempotency_key for item in first + second]
        self.assertEqual(len(keys), len(set(keys)))

    def test_invalid_inputs_are_rejected_before_persistence(self):
        with self.assertRaises(ValueError):
            self.store.create(
                name=" ", rule=self.rule, workflow_definition=self.definition, now=self.now
            )
        with self.assertRaises(ValueError):
            self.store.claim_due(worker_id="worker", now=datetime(2026, 1, 1))
        with self.assertRaises(ValueError):
            self.store.claim_due(worker_id="worker", lease_seconds=0)
        self.assertEqual(self.store.list_jobs(), [])

    def test_stale_job_version_cannot_pause_schedule(self):
        job = self.create()
        self.store.pause(job.job_id, expected_version=job.version, now=self.now)
        with self.assertRaises(RecurringJobConflict):
            self.store.resume(job.job_id, expected_version=job.version, now=self.now)

    def test_occurrence_history_is_queryable(self):
        job = self.create()
        self.store.claim_due(worker_id="worker-a", now=self.now + timedelta(hours=2))
        history = self.store.list_occurrences(job.job_id)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].job_id, job.job_id)


if __name__ == "__main__":
    unittest.main()
