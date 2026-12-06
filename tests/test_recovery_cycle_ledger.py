import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from automation.recovery_cycle_ledger import (
    RecoveryCycleLedger,
    RecoveryCycleLedgerDenied,
    RecoveryCycleAlreadyActive,
    RecoveryCycleLedgerError,
)


class RecoveryCycleLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.allowed = {"tenant-a", "tenant-b"}
        self.ledger = RecoveryCycleLedger(
            str(Path(self.tmp.name) / "workflow.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor in self.allowed and action == "agent:recovery:observe"
            ),
            interrupt_authorize=lambda actor, action, resource: (
                actor == "tenant-a" and action == "agent:recovery:cycle:interrupt"
            ),
            resolve_authorize=lambda actor, action, resource: (
                actor == "tenant-a" and action == "agent:recovery:cycle:resolve"
            ),
        )

    def test_records_owner_scoped_bounded_cycle_summary(self):
        cycle_id = self.ledger.record(
            owner_id="tenant-a", attempted_count=3,
            recovered_count=2, failed_count=1,
        )
        rows = self.ledger.list_for_owner(actor_id="tenant-a")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["cycle_id"], cycle_id)
        self.assertEqual(rows[0]["attempted_count"], 3)
        self.assertEqual(rows[0]["recovered_count"], 2)
        self.assertEqual(rows[0]["failed_count"], 1)
        self.assertEqual(rows[0]["failure_category"], "recovery_failed")
        self.assertNotIn("task_id", rows[0])
        self.assertEqual(self.ledger.list_for_owner(actor_id="tenant-b"), ())

    def test_rejects_unauthorized_record_and_read(self):
        with self.assertRaises(RecoveryCycleLedgerDenied):
            self.ledger.record(
                owner_id="tenant-c", attempted_count=0,
                recovered_count=0, failed_count=0,
            )
        with self.assertRaises(RecoveryCycleLedgerDenied):
            self.ledger.list_for_owner(actor_id="tenant-c")


    def test_cycle_lifecycle_prevents_overlap_and_records_heartbeat(self):
        cycle_id = self.ledger.start_cycle(owner_id="tenant-a")
        with self.assertRaises(RecoveryCycleAlreadyActive):
            self.ledger.start_cycle(owner_id="tenant-a")
        self.ledger.heartbeat(owner_id="tenant-a", cycle_id=cycle_id)
        rows = self.ledger.list_for_owner(actor_id="tenant-a")
        self.assertEqual(rows[0]["status"], "active")
        self.assertIsNotNone(rows[0]["heartbeat_at"])
        self.ledger.finish_cycle(
            owner_id="tenant-a", cycle_id=cycle_id,
            attempted_count=1, recovered_count=1, failed_count=0,
        )
        rows = self.ledger.list_for_owner(actor_id="tenant-a")
        self.assertEqual(rows[0]["status"], "completed")
        self.assertIsNotNone(rows[0]["finished_at"])

    def test_concurrent_cycle_reservations_allow_only_one_owner_winner(self):
        def reserve():
            try:
                return self.ledger.start_cycle(owner_id="tenant-a")
            except RecoveryCycleAlreadyActive:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: reserve(), range(2)))
        self.assertEqual(sum(result != "conflict" for result in results), 1)
        self.assertEqual(sum(result == "conflict" for result in results), 1)

    def test_stale_detection_is_owner_scoped_and_bounded(self):
        cycle_id = self.ledger.start_cycle(owner_id="tenant-a")
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE gate_first_recovery_cycles SET heartbeat_at=? WHERE cycle_id=?",
                ("2000-01-01T00:00:00+00:00", cycle_id),
            )
        self.assertEqual(self.ledger.mark_stale(actor_id="tenant-a", older_than_seconds=60), 1)
        row = self.ledger.list_for_owner(actor_id="tenant-a")[0]
        self.assertEqual(row["status"], "stale")
        self.assertEqual(row["failure_category"], "heartbeat_expired")

    def test_stale_marking_requires_separate_operator_permission(self):
        cycle_id = self.ledger.start_cycle(owner_id="tenant-a")
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE gate_first_recovery_cycles SET heartbeat_at=? WHERE cycle_id=?",
                ("2000-01-01T00:00:00+00:00", cycle_id),
            )
        with self.assertRaises(RecoveryCycleLedgerDenied):
            self.ledger.mark_stale(actor_id="tenant-b", older_than_seconds=60)
        self.assertEqual(self.ledger.mark_stale(actor_id="tenant-a", older_than_seconds=60), 1)
        with self.assertRaises(RecoveryCycleAlreadyActive):
            self.ledger.start_cycle(owner_id="tenant-a")
        with self.assertRaises(RecoveryCycleLedgerDenied):
            self.ledger.resolve_stale(actor_id="tenant-b", cycle_id=cycle_id)
        self.ledger.resolve_stale(actor_id="tenant-a", cycle_id=cycle_id)
        self.assertEqual(self.ledger.list_for_owner(actor_id="tenant-a")[0]["status"], "interrupted")
        with self.assertRaises(RecoveryCycleLedgerError):
            self.ledger.heartbeat(owner_id="tenant-a", cycle_id=cycle_id)
        replacement_cycle_id = self.ledger.start_cycle(owner_id="tenant-a")
        self.assertNotEqual(replacement_cycle_id, cycle_id)

    def test_interruption_preserves_cycle_counts(self):
        cycle_id = self.ledger.start_cycle(owner_id="tenant-a")
        self.ledger.finish_cycle(
            owner_id="tenant-a", cycle_id=cycle_id,
            attempted_count=2, recovered_count=1, failed_count=1,
            status="interrupted",
        )
        row = self.ledger.list_for_owner(actor_id="tenant-a")[0]
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(row["attempted_count"], 2)

    def test_validates_counts_and_identity(self):
        for values in (
            {"attempted_count": 1, "recovered_count": 0, "failed_count": 0},
            {"attempted_count": -1, "recovered_count": 0, "failed_count": 0},
            {"attempted_count": True, "recovered_count": 1, "failed_count": 0},
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    self.ledger.record(owner_id="tenant-a", **values)
        with self.assertRaises(ValueError):
            self.ledger.record(
                owner_id=" tenant-a", attempted_count=0,
                recovered_count=0, failed_count=0,
            )


if __name__ == "__main__":
    unittest.main()
