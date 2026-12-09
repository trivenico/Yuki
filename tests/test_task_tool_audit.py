import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.task_tool_audit import SQLiteTaskToolAuditLog


class SQLiteTaskToolAuditLogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "task-audit.sqlite3")
        self.audit = SQLiteTaskToolAuditLog(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def _append(self, event):
        return self.audit(
            event=event,
            task_id="task-1",
            worker_id="worker-1",
            execution_id="a" * 64,
            action_digest="b" * 64,
            tool_name="safe.read",
        )

    def test_appends_metadata_only_lifecycle_and_verifies_chain(self):
        self._append("task_tool_execution_started")
        self._append("task_tool_execution_completed")
        events = self.audit.list_events(task_id="task-1")
        self.assertEqual(len(events), 2)
        self.assertTrue(self.audit.verify_chain())
        self.assertNotIn("arguments", events[0])
        self.assertNotIn("result", events[0])
        self.assertNotIn("worker-1", str(events))

    def test_rejects_unapproved_event_and_unbounded_metadata(self):
        with self.assertRaises(ValueError):
            self._append("raw_tool_output")
        with self.assertRaises(ValueError):
            self.audit(
                event="task_tool_execution_unknown",
                task_id="task-1",
                worker_id="worker-1",
                execution_id="a" * 64,
                action_digest="b" * 64,
                tool_name="safe.read",
                error_type="private error text with spaces",
            )

    def test_append_fails_closed_when_existing_chain_is_tampered(self):
        self._append("task_tool_execution_started")
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE task_tool_audit_events SET tool_name=? WHERE event_id=1",
                ("tampered.tool",),
            )
        with self.assertRaisesRegex(ValueError, "integrity_check_failed"):
            self._append("task_tool_execution_completed")
        with sqlite3.connect(self.path) as db:
            count = db.execute("SELECT COUNT(*) FROM task_tool_audit_events").fetchone()[0]
        self.assertEqual(count, 1)

    def test_chain_verification_detects_database_tampering(self):
        self._append("task_tool_execution_started")
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE task_tool_audit_events SET tool_name=? WHERE event_id=1",
                ("tampered.tool",),
            )
        self.assertFalse(self.audit.verify_chain())


if __name__ == "__main__":
    unittest.main()
