"""Tests for the durable structured tool execution ledger."""
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.tool_execution_ledger import ExecutionLedgerConflict, SQLiteToolExecutionLedger


class SQLiteToolExecutionLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "execution.sqlite3")
        self.ledger = SQLiteToolExecutionLedger(self.path)
        self.execution_id = "a" * 64

    def prepare(self, *, supported=False):
        return self.ledger.prepare(
            self.execution_id, "call_1", "mail.send",
            {"to": "person@example.test", "subject": "hello"},
            idempotency_supported=supported,
        )

    def test_prepare_is_idempotent_and_does_not_store_raw_arguments(self):
        first = self.prepare()
        second = self.prepare()
        self.assertEqual(first, second)
        self.assertEqual(first["state"], "prepared")
        self.assertNotIn("person@example.test", repr(first))
        self.assertEqual(len(first["payload_hash"]), 64)

    def test_reusing_identity_with_different_payload_or_capability_conflicts(self):
        self.prepare()
        with self.assertRaises(ExecutionLedgerConflict):
            self.ledger.prepare(
                self.execution_id, "call_1", "mail.send", {"to": "other@example.test"}
            )
        with self.assertRaises(ExecutionLedgerConflict):
            self.prepare(supported=True)

    def test_claim_is_atomic_and_only_one_claim_succeeds(self):
        self.prepare()
        first = self.ledger.claim(self.execution_id, "call_1")
        second = self.ledger.claim(self.execution_id, "call_1")
        self.assertEqual(first["state"], "claimed")
        self.assertIsNone(second)

    def test_concurrent_claimers_have_exactly_one_winner(self):
        self.prepare()
        ledgers = [SQLiteToolExecutionLedger(self.path) for _ in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            claims = list(pool.map(
                lambda ledger: ledger.claim(self.execution_id, "call_1"), ledgers
            ))
        self.assertEqual(sum(claim is not None for claim in claims), 1)
        self.assertEqual(self.ledger.get(self.execution_id, "call_1")["state"], "claimed")

    def test_recovery_fence_prevents_prepared_action_from_being_claimed(self):
        self.prepare()
        fenced = self.ledger.fence_not_executed(self.execution_id, "call_1")
        self.assertEqual(fenced["state"], "prepared")
        self.assertIsNone(self.ledger.claim(self.execution_id, "call_1"))
        self.assertEqual(
            self.ledger.get(self.execution_id, "call_1")["state"], "prepared"
        )

    def test_recovery_fence_prevents_claimed_action_from_starting(self):
        self.prepare()
        self.ledger.claim(self.execution_id, "call_1")
        fenced = self.ledger.fence_not_executed(self.execution_id, "call_1")
        self.assertEqual(fenced["state"], "claimed")
        self.assertIsNone(self.ledger.mark_started(self.execution_id, "call_1"))
        self.assertEqual(
            self.ledger.get(self.execution_id, "call_1")["state"], "claimed"
        )

    def test_lifecycle_transitions_are_ordered_and_terminal(self):
        self.prepare()
        self.assertIsNone(self.ledger.mark_started(self.execution_id, "call_1"))
        self.assertEqual(self.ledger.claim(self.execution_id, "call_1")["state"], "claimed")
        self.assertEqual(self.ledger.mark_started(self.execution_id, "call_1")["state"], "started")
        self.assertEqual(self.ledger.complete(self.execution_id, "call_1", "done")["state"], "completed")
        self.assertIsNone(self.ledger.mark_unknown(self.execution_id, "call_1"))
        self.assertEqual(self.ledger.list_recoverable(), [])

    def test_unknown_execution_is_visible_but_never_reclaimable(self):
        self.prepare(supported=True)
        self.ledger.claim(self.execution_id, "call_1")
        self.ledger.mark_started(self.execution_id, "call_1")
        unknown = self.ledger.mark_unknown(self.execution_id, "call_1")
        self.assertEqual(unknown["state"], "unknown")
        self.assertEqual(self.ledger.claim(self.execution_id, "call_1"), None)
        self.assertEqual(self.ledger.list_recoverable()[0]["state"], "unknown")

    def test_started_execution_survives_reopening_database(self):
        self.prepare()
        self.ledger.claim(self.execution_id, "call_1")
        self.ledger.mark_started(self.execution_id, "call_1")
        reopened = SQLiteToolExecutionLedger(self.path)
        self.assertEqual(reopened.get(self.execution_id, "call_1")["state"], "started")
        self.assertEqual(reopened.list_recoverable()[0]["execution_id"], self.execution_id)

    def test_validation_and_recovery_limit_fail_closed(self):
        with self.assertRaises(ValueError):
            self.ledger.prepare("bad", "call_1", "mail.send", {})
        with self.assertRaises(ValueError):
            self.ledger.prepare(self.execution_id, "call_1", "mail.send", {"x": float("nan")})
        with self.assertRaises(ValueError):
            self.ledger.list_recoverable(limit=0)


    def test_completed_result_is_atomic_bounded_and_recoverable(self):
        self.prepare()
        self.ledger.claim(self.execution_id, "call_1")
        self.ledger.mark_started(self.execution_id, "call_1")
        self.ledger.complete(self.execution_id, "call_1", "sent")
        reopened = SQLiteToolExecutionLedger(self.path)
        recovered = reopened.get_result(self.execution_id, "call_1")
        records = reopened.list_for_execution(self.execution_id)
        self.assertEqual(recovered["output"], "sent")
        self.assertEqual(recovered["result_version"], 1)
        self.assertEqual(recovered["result_status"], "completed")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["execution_id"], recovered["execution_id"])
        self.assertEqual(records[0]["call_id"], recovered["call_id"])
        self.assertEqual(records[0]["tool_name"], recovered["tool_name"])
        self.assertEqual(records[0]["state"], "completed")

    def test_lifecycle_events_are_append_only_hash_chained_and_call_bound(self):
        self.prepare()
        self.ledger.claim(self.execution_id, "call_1")
        self.ledger.mark_started(self.execution_id, "call_1")
        self.ledger.complete(self.execution_id, "call_1", "sent")
        events = self.ledger.list_events(self.execution_id, "call_1")
        self.assertEqual(
            [event["event_type"] for event in events],
            ["prepared", "claimed", "started", "completed"],
        )
        self.assertEqual(
            {event["payload_hash"] for event in events},
            {self.ledger.get(self.execution_id, "call_1")["payload_hash"]},
        )
        self.assertEqual(
            events[-1]["result_sha256"],
            self.ledger.get_result(self.execution_id, "call_1")["result_sha256"],
        )
        self.assertTrue(self.ledger.verify_event_chain(self.execution_id))
        self.assertTrue(self.ledger.verify_call_history(self.execution_id, "call_1"))

    def test_call_history_verification_checks_the_execution_wide_chain(self):
        self.prepare()
        self.ledger.prepare(self.execution_id, "call_2", "calendar.read", {})
        self.assertTrue(self.ledger.verify_call_history(self.execution_id, "call_1"))
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE tool_execution_events SET tool_name='calendar.delete' "
                "WHERE execution_id=? AND call_id='call_2'",
                (self.execution_id,),
            )
        self.assertFalse(self.ledger.verify_call_history(self.execution_id, "call_1"))

    def test_lifecycle_event_chain_detects_tampering(self):
        self.prepare()
        self.ledger.claim(self.execution_id, "call_1")
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE tool_execution_events SET tool_name='calendar.delete' WHERE event_id=1"
            )
        self.assertFalse(self.ledger.verify_event_chain())

    def test_missing_event_history_invalidates_existing_ledger_record(self):
        self.prepare()
        self.ledger.claim(self.execution_id, "call_1")
        with self.ledger._connect() as db:
            db.execute(
                "DELETE FROM tool_execution_events WHERE execution_id=? AND call_id=?",
                (self.execution_id, "call_1"),
            )
        self.assertFalse(self.ledger.verify_event_chain(self.execution_id))
        self.assertFalse(self.ledger.verify_call_history(self.execution_id, "call_1"))

    def test_recovery_fence_and_audit_receipt_are_recorded_once(self):
        self.prepare()
        self.ledger.fence_not_executed(self.execution_id, "call_1")
        self.ledger.fence_not_executed(self.execution_id, "call_1")
        self.ledger.mark_recovery_audited(self.execution_id, "call_1", 17)
        self.ledger.mark_recovery_audited(self.execution_id, "call_1", 17)
        events = self.ledger.list_events(self.execution_id, "call_1")
        self.assertEqual(
            [event["event_type"] for event in events],
            ["prepared", "fenced_not_executed", "recovery_audited"],
        )
        self.assertTrue(self.ledger.verify_event_chain(self.execution_id))
        self.assertTrue(self.ledger.verify_call_history(self.execution_id, "call_1"))

    def test_recovery_fence_metadata_must_match_lifecycle_events(self):
        self.prepare()
        self.ledger.fence_not_executed(self.execution_id, "call_1")
        self.assertTrue(self.ledger.verify_call_history(self.execution_id, "call_1"))
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE tool_execution_recovery_fences SET created_at='tampered' "
                "WHERE execution_id=? AND call_id=?",
                (self.execution_id, "call_1"),
            )
        self.assertFalse(self.ledger.verify_call_history(self.execution_id, "call_1"))

    def test_recovery_fence_cannot_be_removed_while_fence_event_remains(self):
        self.prepare()
        self.ledger.fence_not_executed(self.execution_id, "call_1")
        with self.ledger._connect() as db:
            db.execute(
                "DELETE FROM tool_execution_recovery_fences "
                "WHERE execution_id=? AND call_id=?",
                (self.execution_id, "call_1"),
            )
        self.assertFalse(self.ledger.verify_call_history(self.execution_id, "call_1"))

    def test_audited_fence_requires_matching_pending_state_and_receipt(self):
        self.prepare()
        self.ledger.fence_not_executed(self.execution_id, "call_1")
        self.ledger.mark_recovery_audited(self.execution_id, "call_1", 17)
        self.assertTrue(self.ledger.verify_call_history(self.execution_id, "call_1"))
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE tool_execution_recovery_fences SET audit_pending=1 "
                "WHERE execution_id=? AND call_id=?",
                (self.execution_id, "call_1"),
            )
        self.assertFalse(self.ledger.verify_call_history(self.execution_id, "call_1"))

    def test_fence_receipt_identifier_must_be_valid(self):
        self.prepare()
        self.ledger.fence_not_executed(self.execution_id, "call_1")
        self.ledger.mark_recovery_audited(self.execution_id, "call_1", 17)
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE tool_execution_recovery_fences SET audit_event_id=0 "
                "WHERE execution_id=? AND call_id=?",
                (self.execution_id, "call_1"),
            )
        self.assertFalse(self.ledger.verify_call_history(self.execution_id, "call_1"))

    def test_corrupt_completed_result_fails_closed(self):
        self.prepare()
        self.ledger.claim(self.execution_id, "call_1")
        self.ledger.mark_started(self.execution_id, "call_1")
        self.ledger.complete(self.execution_id, "call_1", "sent")
        with self.ledger._connect() as db:
            db.execute("UPDATE tool_execution_ledger SET result_output='forged' WHERE execution_id=? AND call_id=?",
                       (self.execution_id, "call_1"))
        with self.assertRaises(ExecutionLedgerConflict):
            self.ledger.get_result(self.execution_id, "call_1")

    def test_oversized_result_cannot_transition_to_completed(self):
        self.prepare()
        self.ledger.claim(self.execution_id, "call_1")
        self.ledger.mark_started(self.execution_id, "call_1")
        with self.assertRaises(ValueError):
            self.ledger.complete(self.execution_id, "call_1", "x" * 3_601)
        self.assertEqual(self.ledger.get(self.execution_id, "call_1")["state"], "started")


    def test_existing_ledger_schema_is_migrated_for_result_recovery(self):
        legacy_path = str(Path(self.tmp.name) / "legacy.sqlite3")
        with sqlite3.connect(legacy_path) as db:
            db.execute("""CREATE TABLE tool_execution_ledger (
                execution_id TEXT NOT NULL, call_id TEXT NOT NULL, tool_name TEXT NOT NULL,
                payload_hash TEXT NOT NULL, state TEXT NOT NULL,
                idempotency_supported INTEGER NOT NULL, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, PRIMARY KEY (execution_id, call_id))""")
        migrated = SQLiteToolExecutionLedger(legacy_path)
        with migrated._connect() as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(tool_execution_ledger)")}
        self.assertTrue({"result_output", "result_sha256", "result_status", "result_version"} <= columns)


    def test_global_chain_verification_detects_deleted_call_history(self):
        self.prepare()
        with self.ledger._connect() as db:
            db.execute(
                "DELETE FROM tool_execution_events WHERE execution_id=? AND call_id=?",
                (self.execution_id, "call_1"),
            )
        self.assertFalse(self.ledger.verify_event_chain(self.execution_id))

    def test_global_chain_verification_detects_deleted_terminal_event(self):
        self.prepare()
        self.ledger.claim(self.execution_id, "call_1")
        self.ledger.mark_started(self.execution_id, "call_1")
        self.ledger.complete(self.execution_id, "call_1", "sent")
        with self.ledger._connect() as db:
            db.execute(
                """DELETE FROM tool_execution_events
                   WHERE execution_id=? AND call_id=? AND event_type='completed'""",
                (self.execution_id, "call_1"),
            )
        # The surviving hash links are internally consistent; durable state is not.
        self.assertFalse(self.ledger.verify_event_chain(self.execution_id))



if __name__ == "__main__":
    unittest.main()
