import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.cryptographic_audit import (
    HMACSQLiteAuditLedger, AuditIntegrityError, AuditIdempotencyConflict,
)


class TestKeys:
    def __init__(self):
        self.keys = {"audit-v1": b"k" * 32}
        self.active = "audit-v1"

    def current_integrity_key(self):
        return self.active, self.keys[self.active]

    def get_integrity_key(self, key_id):
        return self.keys[key_id]


class HMACSQLiteAuditLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "audit.sqlite3")
        self.keys = TestKeys()
        self.audit = HMACSQLiteAuditLedger(self.path, key_provider=self.keys)

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_and_verify_across_instances(self):
        self.audit.append({"action": "agent.task.completed", "task_id": "task-1"})
        self.audit.append({"action": "agent.review.reconciled", "outcome": "verified"})
        reopened = HMACSQLiteAuditLedger(self.path, key_provider=self.keys)
        self.assertTrue(reopened.verify())
        self.assertEqual(len(reopened.list_events()), 2)

    def test_legacy_database_schema_is_migrated_without_losing_history(self):
        legacy_path = str(Path(self.tmp.name) / "legacy-audit.sqlite3")
        with sqlite3.connect(legacy_path) as db:
            db.execute("""
                CREATE TABLE cryptographic_audit_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    key_id TEXT NOT NULL,
                    event_json TEXT NOT NULL,
                    previous_mac TEXT NOT NULL,
                    event_mac TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
        migrated = HMACSQLiteAuditLedger(legacy_path, key_provider=self.keys)
        event = {"event_id": "legacy-migration-event", "action": "task.created"}
        self.assertEqual(migrated.append(event), 1)
        self.assertTrue(migrated.verify())
        with sqlite3.connect(legacy_path) as db:
            columns = {row[1] for row in db.execute(
                "PRAGMA table_info(cryptographic_audit_events)"
            )}
        self.assertIn("event_id", columns)

    def test_append_is_idempotent_for_same_event_id_and_payload(self):
        event = {
            "event_id": "successor-approved:review-123:2",
            "action": "independent_review.successor_approved",
            "resource": "review-123",
        }
        first = self.audit.append(event)
        replay = self.audit.append(event)

        self.assertEqual(first, replay)
        self.assertEqual(len(self.audit.list_events()), 1)
        self.assertTrue(self.audit.verify())

    def test_concurrent_replays_commit_one_audit_record(self):
        event = {
            "event_id": "concurrent-review-event-1",
            "action": "successor_review.decision",
            "outcome": "verified",
        }
        ledgers = [
            HMACSQLiteAuditLedger(self.path, key_provider=self.keys)
            for _ in range(8)
        ]
        with ThreadPoolExecutor(max_workers=8) as pool:
            sequences = list(pool.map(lambda ledger: ledger.append(event), ledgers))

        self.assertEqual(len(set(sequences)), 1)
        self.assertEqual(len(self.audit.list_events()), 1)
        self.assertTrue(self.audit.verify())

    def test_append_rejects_event_id_reuse_with_different_payload(self):
        self.audit.append({
            "event_id": "decision-event-1",
            "action": "successor_review.decision",
            "outcome": "verified",
        })
        with self.assertRaises(AuditIdempotencyConflict):
            self.audit.append({
                "event_id": "decision-event-1",
                "action": "successor_review.decision",
                "outcome": "failed",
            })
        self.assertEqual(len(self.audit.list_events()), 1)
        self.assertTrue(self.audit.verify())

    def test_append_rejects_malformed_event_id(self):
        with self.assertRaisesRegex(ValueError, "invalid_audit_event_id"):
            self.audit.append({"event_id": "bad event id", "action": "task.created"})

    def test_chain_verifies_across_integrity_key_rotation(self):
        self.audit.append({"action": "task.created", "task_id": "task-1"})
        self.keys.keys["audit-v2"] = b"n" * 32
        self.keys.active = "audit-v2"
        self.audit.append({"action": "task.completed", "task_id": "task-1"})

        self.assertTrue(self.audit.verify())
        events = self.audit.list_events()
        self.assertEqual([item["sequence"] for item in events], [2, 1])

    def test_database_tampering_is_detected_without_integrity_key(self):
        self.audit.append({"action": "task.created", "task_id": "task-1"})
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE cryptographic_audit_events SET event_json=? WHERE sequence=1",
                       ('{"action":"task.deleted"}',))
        self.assertFalse(self.audit.verify())

    def test_append_refuses_to_extend_corrupted_history(self):
        self.audit.append({"action": "task.created", "task_id": "task-1"})
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TRIGGER trg_crypto_audit_no_update")
            db.execute(
                "UPDATE cryptographic_audit_events SET event_json=? WHERE sequence=1",
                ('{"action":"task.tampered"}',),
            )
        with self.assertRaises(AuditIntegrityError):
            self.audit.append({"action": "task.completed", "task_id": "task-1"})
        self.assertFalse(self.audit.verify())

    def test_external_head_anchor_detects_tail_truncation(self):
        self.audit.append({"action": "task.created", "task_id": "task-1"})
        self.audit.append({"action": "task.completed", "task_id": "task-1"})
        anchor = self.audit.head()
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TRIGGER trg_crypto_audit_no_delete")
            db.execute("DELETE FROM cryptographic_audit_events WHERE sequence=2")
        self.assertTrue(self.audit.verify())
        self.assertFalse(self.audit.verify(expected_head=anchor))

    def test_event_deletion_and_update_are_blocked(self):
        self.audit.append({"action": "task.created"})
        with sqlite3.connect(self.path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM cryptographic_audit_events WHERE sequence=1")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE cryptographic_audit_events SET event_json='{}' WHERE sequence=1")

    def test_missing_historical_key_fails_verification(self):
        self.audit.append({"action": "task.created"})
        self.keys.keys.clear()
        self.assertFalse(self.audit.verify())

    def test_rejects_noncanonical_or_oversized_event(self):
        with self.assertRaises(ValueError):
            self.audit.append({"invalid": object()})
        with self.assertRaises(ValueError):
            self.audit.append({"payload": "x" * 9000})

    def test_rejects_non_string_keys_and_naive_timestamps(self):
        with self.assertRaises(ValueError):
            self.audit.append({1: "noncanonical"})
        naive = HMACSQLiteAuditLedger(
            str(Path(self.tmp.name) / "naive.sqlite3"),
            key_provider=self.keys,
            clock=lambda: __import__("datetime").datetime(2026, 1, 1),
        )
        with self.assertRaisesRegex(ValueError, "timezone_aware"):
            naive.append({"action": "task.created"})

    def test_rejects_weak_key_provider_material(self):
        class WeakKeys:
            def current_integrity_key(self):
                return "weak", b"short"
            def get_integrity_key(self, key_id):
                return b"short"
        weak = HMACSQLiteAuditLedger(
            str(Path(self.tmp.name) / "weak.sqlite3"), key_provider=WeakKeys(),
        )
        with self.assertRaises(AuditIntegrityError):
            weak.append({"action": "task.created"})


if __name__ == "__main__":
    unittest.main()
