import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, time, timezone
from pathlib import Path

from automation.recurrence import RecurrenceRule
from automation.recurring_automation_store import (
    RecurringAutomationConflict, RecurringAutomationStore,
)
from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned


class RecurringAutomationStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.fence = OwnerErasureFence(root / "owner-erasure.sqlite3")
        self.store = RecurringAutomationStore(
            root / "recurring.sqlite3", erasure_fence=self.fence,
        )
        self.rule = RecurrenceRule(
            frequency="daily", start_date=date(2026, 1, 1),
            local_time=time(9), timezone_name="UTC",
        )

    def test_committed_schedule_survives_store_reopen(self):
        schedule = self.store.create(
            owner_id="alice", name="Durable review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        reopened = RecurringAutomationStore(
            Path(self.tmp.name) / "recurring.sqlite3", erasure_fence=self.fence,
        )
        restored = reopened.get(owner_id="alice", schedule_id=schedule.schedule_id)
        self.assertEqual(restored, schedule)

    def test_create_and_owner_isolation(self):
        schedule = self.store.create(
            owner_id="alice", name="Daily review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        self.assertEqual(schedule.next_due_at, datetime(2026, 1, 1, 9, tzinfo=timezone.utc))
        self.assertIsNone(self.store.get(owner_id="bob", schedule_id=schedule.schedule_id))
        self.assertEqual(self.store.list_schedules(owner_id="bob"), [])

    def test_materialize_due_is_atomic_and_idempotent_across_retries(self):
        schedule = self.store.create(
            owner_id="alice", name="Daily review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        now = datetime(2026, 1, 3, 10, tzinfo=timezone.utc)
        first = self.store.materialize_due(owner_id="alice", now=now)
        self.assertEqual(len(first), 3)
        self.assertEqual(
            [item.scheduled_for for item in first],
            [
                datetime(2026, 1, 1, 9, tzinfo=timezone.utc),
                datetime(2026, 1, 2, 9, tzinfo=timezone.utc),
                datetime(2026, 1, 3, 9, tzinfo=timezone.utc),
            ],
        )
        self.assertEqual(self.store.materialize_due(owner_id="alice", now=now), [])
        self.assertEqual(len(self.store.list_pending_occurrences(owner_id="alice")), 3)
        self.assertEqual(self.store.get(owner_id="alice", schedule_id=schedule.schedule_id).version, 1)

    def test_concurrent_materialization_does_not_duplicate_occurrences(self):
        self.store.create(
            owner_id="alice", name="Daily review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        now = datetime(2026, 1, 3, 10, tzinfo=timezone.utc)
        barrier = threading.Barrier(2)
        results, errors = [], []

        def materialize():
            try:
                barrier.wait(timeout=3)
                results.extend(self.store.materialize_due(owner_id="alice", now=now))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=materialize) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len({item.occurrence_id for item in results}), 3)
        self.assertEqual(len(self.store.list_pending_occurrences(owner_id="alice")), 3)

    def test_database_rejects_occurrence_owner_mismatch(self):
        schedule = self.store.create(
            owner_id="alice", name="Daily review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "owner does not match schedule"):
            with self.store._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    INSERT INTO recurring_occurrences (
                        occurrence_id, schedule_id, owner_id, scheduled_for,
                        state, created_at
                    ) VALUES (?, ?, ?, ?, 'pending', ?)
                """, (
                    "forged-occurrence", schedule.schedule_id, "bob",
                    "2026-01-01T09:00:00+00:00", "2026-01-01T08:00:00+00:00",
                ))

    def test_occurrence_identity_cannot_be_rebound(self):
        schedule = self.store.create(
            owner_id="alice", name="Daily review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        occurrence = self.store.materialize_due(
            owner_id="alice", now=datetime(2026, 1, 1, 10, tzinfo=timezone.utc),
        )[0]
        with self.assertRaisesRegex(sqlite3.IntegrityError, "identity is immutable"):
            with self.store._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "UPDATE recurring_occurrences SET scheduled_for=? WHERE occurrence_id=?",
                    ("2026-01-02T09:00:00+00:00", occurrence.occurrence_id),
                )

    def test_mark_enqueued_is_idempotent_and_owner_bound(self):
        self.store.create(
            owner_id="alice", name="Daily review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        occurrence = self.store.materialize_due(
            owner_id="alice", now=datetime(2026, 1, 1, 10, tzinfo=timezone.utc),
        )[0]
        with self.assertRaises(KeyError):
            self.store.mark_enqueued(owner_id="bob", occurrence_id=occurrence.occurrence_id)
        first = self.store.mark_enqueued(owner_id="alice", occurrence_id=occurrence.occurrence_id)
        second = self.store.mark_enqueued(owner_id="alice", occurrence_id=occurrence.occurrence_id)
        self.assertEqual(first.state, "enqueued")
        self.assertEqual(second.state, "enqueued")
        self.assertEqual(self.store.list_pending_occurrences(owner_id="alice"), [])

    def test_validated_workflow_definition_survives_store_reopen(self):
        definition = [
            {
                "name": "review", "action": "note",
                "argument": "Review the weekly summary",
                "requires_approval": True,
            }
        ]
        schedule = self.store.create(
            owner_id="alice", name="Workflow schedule", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
            workflow_definition=definition,
        )
        self.assertEqual(schedule.workflow_definition, definition)
        reopened = RecurringAutomationStore(
            Path(self.tmp.name) / "recurring.sqlite3", erasure_fence=self.fence,
        )
        restored = reopened.get(owner_id="alice", schedule_id=schedule.schedule_id)
        self.assertEqual(restored.workflow_definition, definition)

    def test_workflow_definition_rejects_unallowlisted_actions(self):
        with self.assertRaisesRegex(ValueError, "not allow-listed"):
            self.store.create(
                owner_id="alice", name="Unsafe workflow", rule=self.rule,
                workflow_definition=[
                    {"name": "run", "action": "shell", "argument": "whoami"}
                ],
            )

    def test_versioned_enable_update_rejects_stale_writer(self):
        schedule = self.store.create(
            owner_id="alice", name="Daily review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        disabled = self.store.set_enabled(
            owner_id="alice", schedule_id=schedule.schedule_id,
            enabled=False, expected_version=0,
        )
        self.assertFalse(disabled.enabled)
        with self.assertRaises(RecurringAutomationConflict):
            self.store.set_enabled(
                owner_id="alice", schedule_id=schedule.schedule_id,
                enabled=True, expected_version=0,
            )

    def test_erasure_tombstone_blocks_reads_and_writes(self):
        schedule = self.store.create(
            owner_id="alice", name="Daily review", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        self.fence.create_tombstone(owner_id="alice", request_id="erase-1")
        with self.assertRaises(OwnerErasureTombstoned):
            self.store.get(owner_id="alice", schedule_id=schedule.schedule_id)
        with self.assertRaises(OwnerErasureTombstoned):
            self.store.materialize_due(
                owner_id="alice", now=datetime(2026, 1, 2, 10, tzinfo=timezone.utc),
            )


    def test_occurrence_outbox_and_enqueue_ack_survive_store_reopen(self):
        schedule = self.store.create(
            owner_id="alice", name="Durable outbox", rule=self.rule,
            now=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        )
        occurrence = self.store.materialize_due(
            owner_id="alice", now=datetime(2026, 1, 1, 10, tzinfo=timezone.utc),
        )[0]
        reopened = RecurringAutomationStore(
            Path(self.tmp.name) / "recurring.sqlite3", erasure_fence=self.fence,
        )
        pending = reopened.list_pending_occurrences(owner_id="alice")
        self.assertEqual([item.occurrence_id for item in pending], [occurrence.occurrence_id])
        acknowledged = reopened.mark_enqueued(
            owner_id="alice", occurrence_id=occurrence.occurrence_id,
        )
        self.assertEqual(acknowledged.state, "enqueued")
        repeated_acknowledgement = reopened.mark_enqueued(
            owner_id="alice", occurrence_id=occurrence.occurrence_id,
        )
        self.assertEqual(repeated_acknowledgement, acknowledged)
        reopened_again = RecurringAutomationStore(
            Path(self.tmp.name) / "recurring.sqlite3", erasure_fence=self.fence,
        )
        self.assertEqual(
            reopened_again.list_pending_occurrences(owner_id="alice"), [],
        )
        self.assertEqual(
            reopened_again.get(owner_id="alice", schedule_id=schedule.schedule_id).version,
            1,
        )


if __name__ == "__main__":
    unittest.main()
