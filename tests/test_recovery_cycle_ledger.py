import tempfile
import unittest
from pathlib import Path

from automation.recovery_cycle_ledger import (
    RecoveryCycleLedger,
    RecoveryCycleLedgerDenied,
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
            self.ledger.list_for_owner(actor_id="tenant-b")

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
