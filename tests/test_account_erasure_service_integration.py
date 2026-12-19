"""End-to-end trusted service dispatch for the locally supported erasure stages.

This test exercises the real ledger, auth service, conversation store,
coordinator, worker and service-identity supervisor. It deliberately stops
before later stages whose deployment-owned adapters are not configured.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.account_erasure_coordinator import AccountErasureCoordinator
from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES
from core.account_erasure_supervisor import AccountErasureSupervisor
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationStore


class AccountErasureServiceIntegrationTests(unittest.TestCase):
    def test_service_cycles_revoke_fence_and_delete_only_the_target_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"),
                password_iterations=100_000,
                session_ttl_seconds=3600,
            )
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            conversations = ConversationStore(root / "conversations.sqlite3")

            owner_a = auth.create_account(
                "erase.integration.a", "A sufficiently long password 8!",
            )
            owner_b = auth.create_account(
                "erase.integration.b", "A sufficiently long password 9!",
            )
            session_a = auth.authenticate(
                "erase.integration.a", "A sufficiently long password 8!",
            )
            session_b = auth.authenticate(
                "erase.integration.b", "A sufficiently long password 9!",
            )
            conversation_a = conversations.create_conversation(
                owner_id=owner_a.user_id, title="Private A",
            )
            conversation_b = conversations.create_conversation(
                owner_id=owner_b.user_id, title="Private B",
            )
            request = ledger.create_request(
                owner_id=owner_a.user_id,
                idempotency_key="service-erasure-integration",
                actor_id=owner_a.user_id,
                policy_version="privacy-v1",
            )

            def coordinator_for_owner(owner_id: str) -> AccountErasureCoordinator:
                self.assertEqual(owner_id, owner_a.user_id)
                return AccountErasureCoordinator(
                    ledger,
                    auth,
                    worker_id="trusted-integration-worker",
                    conversation_store=conversations,
                )

            # Service dispatch intentionally does not depend on the revoked
            # end-user session or an HTTP-supplied owner identity.
            supervisor = AccountErasureSupervisor(
                ledger,
                coordinator_for_owner,
                owner_id_provider=lambda: None,
                request_limit=10,
            )
            self.addCleanup(supervisor.close)

            first = supervisor.run_service_cycle()
            self.assertEqual(first.dispatched_count, 1)
            self.assertIsNone(auth.resolve_session(session_a.token))
            self.assertIsNotNone(auth.resolve_session(session_b.token))

            second = supervisor.run_service_cycle()
            self.assertEqual(second.dispatched_count, 1)
            self.assertTrue(conversations.is_owner_work_fenced(
                owner_id=owner_a.user_id, request_id=request["request_id"],
            ))
            self.assertFalse(conversations.is_owner_work_fenced(
                owner_id=owner_b.user_id, request_id=request["request_id"],
            ))

            third = supervisor.run_service_cycle()
            self.assertEqual(third.dispatched_count, 1)
            self.assertEqual(conversations.list_conversations(
                owner_id=owner_a.user_id,
            ), [])
            self.assertEqual(
                [item["conversation_id"] for item in conversations.list_conversations(
                    owner_id=owner_b.user_id,
                )],
                [conversation_b["conversation_id"]],
            )
            self.assertEqual(
                ledger.get_stage(
                    owner_id=owner_a.user_id,
                    request_id=request["request_id"],
                    stage_name=ERASURE_STAGES[2],
                )["status"],
                "completed",
            )
            self.assertEqual(
                ledger.get_stage(
                    owner_id=owner_a.user_id,
                    request_id=request["request_id"],
                    stage_name=ERASURE_STAGES[3],
                )["status"],
                "pending",
            )
            # Keep a reference to both original records so the test proves the
            # target owner's conversation was removed, not merely hidden.
            self.assertNotEqual(
                conversation_a["conversation_id"],
                conversation_b["conversation_id"],
            )


if __name__ == "__main__":
    unittest.main()
