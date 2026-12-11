"""Regression coverage for live conversation tool-ledger reconciliation."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_service import ConversationService
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.tool_execution_ledger import SQLiteToolExecutionLedger


class _NoApprovals:
    def authorize_tool(self, name):
        return False


class ConversationToolRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        root = Path(self.tempdir.name)
        self.store = ConversationStore(root / "conversations.sqlite")
        self.conversation = self.store.create_conversation(owner_id="owner-a")
        self.request_id = "tool-recovery-live-ledger"
        self.execution_id = hashlib.sha256(json.dumps(
            ["yuki-conversation-tool-execution:v1", "owner-a",
             self.conversation["conversation_id"], self.request_id],
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        self.store.append_message(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            role="user", content="Perform the approved operation",
            idempotency_key=self.request_id, expected_version=0,
            generation_request_id=self.request_id,
        )
        self.store.update_generation_checkpoint(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            request_id=self.request_id,
            checkpoint={"phase": "model_running", "tool_recovery": {
                "state": "operator_review_required", "call_count": 1,
                "completed_count": 1, "recoverable_result_count": 1,
                "prepared_count": 0, "claimed_count": 0,
                "started_count": 0, "unknown_count": 0,
                "automatic_replay": False,
            }},
        )
        self.store.finish_generation(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            request_id=self.request_id, status="interrupted",
        )

    def _service(self, ledger):
        protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
        loop = AgentExecutionLoop(
            lambda **kwargs: {"text": "unused", "tool_calls": {"tool_calls": []}},
            protocol,
        )
        return ConversationService(self.store, loop, tool_execution_ledger=ledger)

    def test_live_ledger_reconciles_completed_call_and_hides_internal_identifiers(self):
        ledger = SQLiteToolExecutionLedger(
            str(Path(self.tempdir.name) / "tool-ledger.sqlite")
        )
        ledger.prepare(self.execution_id, "call_1", "mail.send", {"to": "person@example.test"})
        ledger.claim(self.execution_id, "call_1")
        ledger.mark_started(self.execution_id, "call_1")
        ledger.complete(self.execution_id, "call_1", "message accepted")

        result = self._service(ledger).tool_recovery_status(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["state"], "all_tool_calls_completed_with_results")
        self.assertEqual(result[0]["counts"]["recoverable_result_count"], 1)
        self.assertEqual(result[0]["reconciliation_source"], "live_ledger")
        self.assertNotIn("execution_id", result[0])
        self.assertNotIn("call_id", result[0])
        self.assertNotIn("tool_name", result[0])
        self.assertNotIn("message accepted", repr(result[0]))

    def test_malformed_live_ledger_record_fails_closed(self):
        class MalformedLedger:
            def prepare(self, *args, **kwargs): pass
            def claim(self, *args, **kwargs): pass
            def mark_started(self, *args, **kwargs): pass
            def complete(self, *args, **kwargs): pass
            def mark_unknown(self, *args, **kwargs): pass
            def get(self, *args, **kwargs): pass
            def get_result(self, *args, **kwargs): pass
            def list_for_execution(self, execution_id):
                return [{
                    "execution_id": execution_id, "call_id": "call_1",
                    "tool_name": "mail.send", "state": "completed",
                    "idempotency_supported": False, "created_at": "now",
                    "updated_at": "now",
                }]

        result = self._service(MalformedLedger()).tool_recovery_status(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
        )
        self.assertEqual(result[0]["state"], "outcome_unknown")
        self.assertEqual(result[0]["counts"], {})
        self.assertEqual(result[0]["reconciliation_source"], "ledger_record_invalid")

    def test_duplicate_live_ledger_call_identity_fails_closed(self):
        class DuplicateLedger:
            def prepare(self, *args, **kwargs): pass
            def claim(self, *args, **kwargs): pass
            def mark_started(self, *args, **kwargs): pass
            def complete(self, *args, **kwargs): pass
            def mark_unknown(self, *args, **kwargs): pass
            def get(self, *args, **kwargs): pass
            def get_result(self, *args, **kwargs): pass
            def list_for_execution(self, execution_id):
                record = {
                    "execution_id": execution_id, "call_id": "call_1",
                    "tool_name": "mail.send", "payload_hash": "a" * 64,
                    "state": "prepared", "idempotency_supported": False,
                    "created_at": "now", "updated_at": "now",
                }
                return [record, dict(record)]

        result = self._service(DuplicateLedger()).tool_recovery_status(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
        )
        self.assertEqual(result[0]["state"], "outcome_unknown")
        self.assertEqual(result[0]["reconciliation_source"], "ledger_record_invalid")


if __name__ == "__main__":
    unittest.main()
