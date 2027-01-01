import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from automation.worker_fleet_audit import (
    WorkerFleetAuditCapacityError, WorkerFleetAuditStore,
)


class WorkerFleetAuditStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "fleet-audit.sqlite")
        self.store = WorkerFleetAuditStore(self.path)

    def append(self, worker, *, store=None):
        return (store or self.store).append(
            operation="start", outcome="started", payload={"worker": worker},
        )

    def test_append_list_and_verify_hash_chain(self):
        first = self.store.append(
            operation="start", outcome="started",
            payload={"started_worker_ids": ["worker-a"]},
            occurred_at="2026-12-07T10:00:00+00:00",
        )
        second = self.store.append(
            operation="stop", outcome="stopped",
            payload={"stopped_worker_ids": ["worker-a"]},
            occurred_at="2026-12-07T10:01:00+00:00",
        )
        self.assertEqual(first["sequence"], 1)
        self.assertEqual(second["sequence"], 2)
        self.assertEqual(second["previous_hash"], first["entry_hash"])
        self.assertEqual(
            self.store.list_events()[0]["payload"]["started_worker_ids"], ["worker-a"],
        )
        self.assertEqual(self.store.list_events(after_sequence=1)[0]["sequence"], 2)
        self.assertTrue(self.store.verify_integrity()["valid"])

    def test_integrity_verification_detects_payload_tampering(self):
        self.append("worker-a")
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute(
                    "UPDATE worker_fleet_audit SET payload_json=? WHERE sequence=1",
                    ('{"worker":"worker-b"}',),
                )
        result = self.store.verify_integrity()
        self.assertFalse(result["valid"])
        self.assertEqual(result["failed_sequence"], 1)
        self.assertEqual(result["reason"], "entry_hash_invalid")

    def test_integrity_verification_detects_deleted_middle_entry(self):
        for worker in ("a", "b", "c"):
            self.append(worker)
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("DELETE FROM worker_fleet_audit WHERE sequence=2")
        result = self.store.verify_integrity()
        self.assertFalse(result["valid"])
        self.assertEqual(result["failed_sequence"], 3)
        self.assertEqual(result["reason"], "chain_link_invalid")

    def test_fixed_capacity_fails_closed(self):
        tiny = WorkerFleetAuditStore(
            str(Path(self.tmp.name) / "tiny.sqlite"), max_entries=1,
        )
        self.append("worker-a", store=tiny)
        with self.assertRaises(WorkerFleetAuditCapacityError):
            self.append("worker-b", store=tiny)
        self.assertEqual(tiny.get_status()["entries"], 1)

    def test_rejects_unknown_events_unbounded_payload_and_naive_timestamps(self):
        with self.assertRaisesRegex(ValueError, "event_invalid"):
            self.store.append(operation="restart", outcome="started", payload={})
        with self.assertRaises(ValueError) as raised:
            self.store.append(
                operation="start", outcome="started",
                payload={"data": "x" * 33_000},
            )
        self.assertEqual(str(raised.exception), "worker_fleet_audit_payload_too_large")
        with self.assertRaisesRegex(ValueError, "timestamp_must_be_aware"):
            self.store.append(
                operation="start", outcome="started", payload={},
                occurred_at="2026-12-07T10:00:00",
            )


if __name__ == "__main__":
    unittest.main()
