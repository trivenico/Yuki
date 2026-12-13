import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from automation.specialist_tool_audit import (
    SpecialistToolAuditCapacityError, SpecialistToolAuditStore,
)


class SpecialistToolAuditStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "tool-audit.sqlite3")
        self.store = SpecialistToolAuditStore(self.path)

    def append(self, correlation_id=None, *, store=None):
        return (store or self.store).append(
            correlation_id=correlation_id or str(uuid.uuid4()),
            event_type="tool_execution", outcome="started",
            payload={"agent_id": "research", "tool": "workspace.read"},
        )

    def test_hash_chain_and_correlated_paginated_history(self):
        correlation = str(uuid.uuid4())
        first = self.append(correlation)
        second = self.append(correlation)
        self.assertEqual((first["sequence"], second["sequence"]), (1, 2))
        self.assertEqual(len(self.store.list_events(after_sequence=0, limit=1)), 1)
        self.assertEqual(
            self.store.list_events(after_sequence=1, limit=1)[0]["sequence"], 2,
        )
        self.assertEqual(
            len(self.store.list_events(correlation_id=correlation, limit=10)), 2,
        )
        self.assertEqual(
            len(self.store.list_events(agent_id="research", limit=10)), 2,
        )
        self.assertTrue(self.store.verify_integrity()["valid"])

    def test_fixed_capacity_refuses_new_events_without_pruning_history(self):
        tiny = SpecialistToolAuditStore(
            str(Path(self.tmp.name) / "tiny.sqlite3"), max_entries=1,
        )
        self.append(store=tiny)
        with self.assertRaises(SpecialistToolAuditCapacityError):
            self.append(store=tiny)
        self.assertEqual(len(tiny.list_events(limit=10)), 1)
        self.assertTrue(tiny.verify_integrity()["valid"])

    def test_tampered_payload_is_detected(self):
        self.append()
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.execute(
                    "UPDATE specialist_tool_audit SET payload_json=? WHERE sequence=1",
                    ('{"agent_id":"changed","tool":"workspace.read"}',),
                )
        result = self.store.verify_integrity()
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "entry_hash_invalid")

    def test_rejects_invalid_correlation_and_unbounded_page(self):
        with self.assertRaises(ValueError):
            self.store.append(
                correlation_id="not-a-uuid", event_type="tool_execution",
                outcome="started", payload={},
            )
        with self.assertRaises(ValueError):
            self.store.list_events(limit=201)

    def test_rejects_non_json_payload_and_reports_capacity(self):
        with self.assertRaises(ValueError):
            self.store.append(
                correlation_id=str(uuid.uuid4()), event_type="tool_execution",
                outcome="started", payload={"value": object()},
            )
        self.assertEqual(self.store.get_status()["entries"], 0)


if __name__ == "__main__":
    unittest.main()
