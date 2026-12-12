"""Tests for append-only conversation tool recovery audit events."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.conversation_tool_recovery_audit import (
    ConversationToolRecoveryAuditError,
    SQLiteConversationToolRecoveryAuditLog,
)


class ConversationToolRecoveryAuditTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.path = str(Path(self.tempdir.name) / "recovery-audit.sqlite")
        self.audit = SQLiteConversationToolRecoveryAuditLog(self.path)
        self.fields = {
            "owner_id": "owner-a", "conversation_id": "conversation-123456",
            "request_id": "request-1", "execution_id": "a" * 64,
            "call_id": "call_1", "action_digest": "b" * 64,
            "tool_name": "mail.send", "actor_id": "admin-1",
            "decision": "unresolved", "reason": "Provider outcome cannot be established.",
        }

    def _append(self, expected=0, **overrides):
        values = {**self.fields, **overrides}
        return self.audit.append_resolution(
            **values, expected_last_event_id=expected,
        )

    def test_append_is_hash_chained_and_owner_scoped(self):
        event_id = self._append()
        self.assertEqual(event_id, 1)
        self.assertTrue(self.audit.verify_chain())
        rows = self.audit.list_events(
            owner_id="owner-a", conversation_id="conversation-123456",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["decision"], "unresolved")
        self.assertNotIn("reason", rows[0])
        self.assertNotIn("actor_id", rows[0])
        self.assertEqual(self.audit.list_events(
            owner_id="owner-b", conversation_id="conversation-123456",
        ), [])

    def test_stale_event_id_is_rejected(self):
        self._append()
        with self.assertRaises(ConversationToolRecoveryAuditError):
            self._append(expected=0, decision="executed")

    def test_reason_and_actor_are_hashed_not_persisted(self):
        self._append()
        with sqlite3.connect(self.path) as db:
            row = db.execute(
                "SELECT actor_hash,reason_hash FROM conversation_tool_recovery_events"
            ).fetchone()
        self.assertNotIn(self.fields["actor_id"], row)
        self.assertNotIn(self.fields["reason"], row)
        self.assertEqual(len(row[0]), 64)
        self.assertEqual(len(row[1]), 64)

    def test_tampered_event_breaks_chain_and_blocks_append(self):
        self._append()
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE conversation_tool_recovery_events SET decision='executed' WHERE event_id=1"
            )
        self.assertFalse(self.audit.verify_chain())
        with self.assertRaises(ConversationToolRecoveryAuditError):
            self._append(expected=1)

    def test_history_read_fails_closed_when_chain_is_tampered(self):
        self._append()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE conversation_tool_recovery_events SET decision='executed' WHERE event_id=1")
        with self.assertRaises(ConversationToolRecoveryAuditError):
            self.audit.list_events(owner_id="owner-a", conversation_id="conversation-123456")

    def test_latest_event_returns_verified_complete_call_binding(self):
        self._append(decision="not_executed")
        event = self.audit.latest_event(
            owner_id="owner-a", conversation_id="conversation-123456",
            execution_id="a" * 64, call_id="call_1",
        )
        self.assertEqual(event["request_id"], "request-1")
        self.assertEqual(event["action_digest"], "b" * 64)
        self.assertEqual(event["tool_name"], "mail.send")
        self.assertEqual(event["decision"], "not_executed")

    def test_latest_event_fails_closed_when_global_chain_is_tampered(self):
        self._append(decision="not_executed")
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE conversation_tool_recovery_events SET request_id='other-request' "
                "WHERE event_id=1"
            )
        with self.assertRaises(ConversationToolRecoveryAuditError):
            self.audit.latest_event(
                owner_id="owner-a", conversation_id="conversation-123456",
                execution_id="a" * 64, call_id="call_1",
            )

    def test_invalid_decision_and_short_reason_are_rejected(self):
        with self.assertRaises(ValueError):
            self._append(decision="replay")
        with self.assertRaises(ValueError):
            self._append(reason="no")


if __name__ == "__main__":
    unittest.main()
