"""Regression tests for the durable approval audit log."""
import tempfile
import unittest
from pathlib import Path

from core.approval_audit import SQLiteApprovalAuditLog


class SQLiteApprovalAuditLogTests(unittest.TestCase):
    def test_events_persist_across_instances_and_exclude_action_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            first = SQLiteApprovalAuditLog(path)
            first.append(
                event_type="requested",
                pending_id="pending-1",
                actor="owner",
                skill_id="notes.write",
            )
            second = SQLiteApprovalAuditLog(path)
            events = second.list_events()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["event_type"], "requested")
            self.assertEqual(events[0]["pending_id_hash"], SQLiteApprovalAuditLog._digest("pending-1"))
            self.assertNotIn("pending_id", events[0])
            self.assertNotIn("arguments", events[0])
            self.assertNotIn("action", events[0])

    def test_rejects_unknown_event_and_invalid_identifiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            with self.assertRaises(ValueError):
                audit.append(event_type="payload", pending_id="p", actor="owner", skill_id="x")
            with self.assertRaises(ValueError):
                audit.append(event_type="requested", pending_id="", actor="owner", skill_id="x")

    def test_audit_chain_verifies_and_detects_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            audit = SQLiteApprovalAuditLog(path)
            audit.append(event_type="requested", pending_id="pending-1", actor="owner-secret", skill_id="notes.write")
            audit.append(event_type="approved", pending_id="pending-1", actor="owner-secret", skill_id="notes.write")
            self.assertTrue(audit.verify_chain())
            import sqlite3
            db = sqlite3.connect(path)
            try:
                db.execute("UPDATE approval_audit_events SET skill_id = 'tampered' WHERE event_id = 1")
                db.commit()
            finally:
                db.close()
            self.assertFalse(audit.verify_chain())

    def test_pending_bearer_token_is_not_persisted_in_plaintext(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            audit = SQLiteApprovalAuditLog(path)
            audit.append(event_type="requested", pending_id="secret-pending-token", actor="owner", skill_id="notes.write")
            with open(path, "rb") as handle:
                self.assertNotIn(b"secret-pending-token", handle.read())
            self.assertTrue(audit.verify_chain())

    def test_actor_identifier_is_not_persisted_in_plaintext(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            audit = SQLiteApprovalAuditLog(path)
            audit.append(event_type="requested", pending_id="pending-1", actor="secret-actor-123", skill_id="notes.write")
            with open(path, "rb") as handle:
                self.assertNotIn(b"secret-actor-123", handle.read())

    def test_invalid_snapshot_is_a_supported_audit_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(
                event_type="invalid_snapshot", pending_id="pending-1",
                actor="owner", skill_id="notes.write",
            )
            self.assertEqual(audit.list_events()[0]["event_type"], "invalid_snapshot")
            self.assertTrue(audit.verify_chain())

    def test_pending_hash_migration_preserves_recovery_resolution_hash_metadata(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "legacy-audit.sqlite3")
            pending_hash = SQLiteApprovalAuditLog._digest("legacy-pending")
            actor_hash = SQLiteApprovalAuditLog._digest("operator")
            subject_hash = SQLiteApprovalAuditLog._digest("subject-owner")
            reason_hash = SQLiteApprovalAuditLog._digest("reviewed evidence")
            created_at = "2026-12-01T00:00:00+00:00"
            event_hash = SQLiteApprovalAuditLog._event_hash(
                "recovery_resolved_not_executed", pending_hash, actor_hash,
                "notes.write", created_at, "0" * 64, reason_hash, subject_hash, 7,
            )
            db = sqlite3.connect(path)
            try:
                db.execute("""CREATE TABLE approval_audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,
                    pending_id TEXT NOT NULL DEFAULT '[redacted]', actor_hash TEXT NOT NULL,
                    skill_id TEXT NOT NULL, created_at TEXT NOT NULL, previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL, resolution_reason_hash TEXT,
                    subject_actor_hash TEXT, resolution_started_event_id INTEGER
                )""")
                db.execute("""INSERT INTO approval_audit_events
                    (event_id,event_type,pending_id,actor_hash,skill_id,created_at,previous_hash,event_hash,
                     resolution_reason_hash,subject_actor_hash,resolution_started_event_id)
                    VALUES (8,'recovery_resolved_not_executed','[redacted]',?,?,?,?,?,?,?,?)""",
                    (actor_hash, "notes.write", created_at, "0" * 64, event_hash,
                     reason_hash, subject_hash, 7))
                db.commit()
            finally:
                db.close()

            audit = SQLiteApprovalAuditLog(path)
            self.assertTrue(audit.verify_chain())
            db = sqlite3.connect(path)
            try:
                row = db.execute("""SELECT resolution_reason_hash,subject_actor_hash,
                    resolution_started_event_id FROM approval_audit_events WHERE event_id=8""").fetchone()
            finally:
                db.close()
            self.assertEqual(row, (reason_hash, subject_hash, 7))

    def test_list_limit_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            for limit in (0, -1, 10001, True):
                with self.assertRaises(ValueError):
                    audit.list_events(limit=limit)


if __name__ == "__main__":
    unittest.main()
