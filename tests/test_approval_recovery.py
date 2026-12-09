"""Tests for restart-time approval execution recovery discovery."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.approval_audit import SQLiteApprovalAuditLog
from core.approval_recovery import ApprovalRecoveryScanner


class ApprovalRecoveryScannerTests(unittest.TestCase):
    def test_scan_classifies_interrupted_and_ambiguous_without_replaying(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            audit = SQLiteApprovalAuditLog(path)
            audit.append(event_type="execution_started", pending_id="pending-interrupted",
                         actor="owner", skill_id="email.send")
            audit.append(event_type="execution_started", pending_id="pending-unknown",
                         actor="owner", skill_id="calendar.create")
            audit.append(event_type="outcome_unknown", pending_id="pending-unknown",
                         actor="owner", skill_id="calendar.create")
            audit.append(event_type="execution_started", pending_id="pending-complete",
                         actor="owner", skill_id="notes.write")
            audit.append(event_type="executed", pending_id="pending-complete",
                         actor="owner", skill_id="notes.write")

            candidates = ApprovalRecoveryScanner(audit).scan()
            self.assertEqual([item.status for item in candidates],
                             ["interrupted", "outcome_unknown"])
            self.assertEqual(len(candidates), 2)
            self.assertTrue(all(item.pending_id_hash for item in candidates))
            self.assertTrue(all(not hasattr(item, "pending_id") for item in candidates))
            self.assertTrue(all(not hasattr(item, "arguments") for item in candidates))

    def test_scan_fails_closed_when_audit_chain_is_tampered(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            audit = SQLiteApprovalAuditLog(path)
            audit.append(event_type="execution_started", pending_id="pending-1",
                         actor="owner", skill_id="notes.write")
            with sqlite3.connect(path) as db:
                db.execute("UPDATE approval_audit_events SET skill_id = 'tampered'")
            with self.assertRaisesRegex(RuntimeError, "integrity_check_failed"):
                ApprovalRecoveryScanner(audit).scan()

    def test_scan_limit_is_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            scanner = ApprovalRecoveryScanner(audit)
            for limit in (0, -1, 10001, True):
                with self.assertRaises(ValueError):
                    scanner.scan(limit=limit)


if __name__ == "__main__":
    unittest.main()
