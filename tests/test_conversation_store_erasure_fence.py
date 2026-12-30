"""Regression tests for owner-work fencing and conversation erasure."""
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from core.conversation_store import (
    AccountErasureInProgress, ConversationConflict, ConversationStore,
)


class ConversationErasureFenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = ConversationStore(Path(self.temp.name) / "conversations.sqlite3")
        self.owner = "owner-erasure-test"

    def test_fence_blocks_new_conversations_and_message_writes(self):
        conversation = self.store.create_conversation(owner_id=self.owner)
        report = self.store.fence_owner_work(owner_id=self.owner, request_id="erase-1")
        self.assertEqual(report["active_generation_leases"], 0)
        self.assertTrue(self.store.is_owner_work_fenced(owner_id=self.owner, request_id="erase-1"))
        with self.assertRaises(AccountErasureInProgress):
            self.store.create_conversation(owner_id=self.owner)
        with self.assertRaises(AccountErasureInProgress):
            self.store.append_message(
                owner_id=self.owner, conversation_id=conversation["conversation_id"],
                role="user", content="hello", idempotency_key="message-1",
            )

    def test_fence_is_idempotent_but_cannot_be_rebound(self):
        self.store.fence_owner_work(owner_id=self.owner, request_id="erase-1")
        self.store.fence_owner_work(owner_id=self.owner, request_id="erase-1")
        with self.assertRaises(ConversationConflict):
            self.store.fence_owner_work(owner_id=self.owner, request_id="erase-2")

    def test_active_lease_prevents_owner_conversation_erasure(self):
        conversation = self.store.create_conversation(owner_id=self.owner)
        self.store.acquire_generation_lease(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            lease_token="lease-1",
        )
        self.store.fence_owner_work(owner_id=self.owner, request_id="erase-1")
        with self.assertRaises(ConversationConflict):
            self.store.delete_all_owner_conversations(owner_id=self.owner, request_id="erase-1")

    def test_drained_owner_erasure_deletes_data_and_retains_fence(self):
        first = self.store.create_conversation(owner_id=self.owner)
        self.store.append_message(
            owner_id=self.owner, conversation_id=first["conversation_id"],
            role="user", content="private", idempotency_key="message-1",
        )
        self.store.fence_owner_work(owner_id=self.owner, request_id="erase-1")
        result = self.store.delete_all_owner_conversations(owner_id=self.owner, request_id="erase-1")
        self.assertEqual(result["conversations_deleted"], 1)
        self.assertEqual(result["messages_deleted"], 1)
        self.assertTrue(self.store.is_owner_work_fenced(owner_id=self.owner))
        with self.assertRaises(AccountErasureInProgress):
            self.store.create_conversation(owner_id=self.owner)

    def test_fence_prevents_lease_renewal_and_cancels_running_generation(self):
        conversation = self.store.create_conversation(owner_id=self.owner)
        self.store.append_message(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            role="user", content="start", idempotency_key="message-1",
            generation_request_id="generation-1",
        )
        self.store.acquire_generation_lease(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            lease_token="lease-1",
        )
        self.store.fence_owner_work(owner_id=self.owner, request_id="erase-1")
        self.assertIsNone(self.store.renew_generation_lease(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            lease_token="lease-1",
        ))
        self.assertTrue(self.store.finish_generation(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            request_id="generation-1", status="completed",
        ))
        with closing(sqlite3.connect(self.store.database_path)) as db:
            status = db.execute(
                "SELECT status FROM conversation_generation_runs WHERE owner_id=? AND request_id=?",
                (self.owner, "generation-1"),
            ).fetchone()[0]
        self.assertEqual(status, "cancelled")


    def test_shared_tombstone_cancels_generation_completion_but_allows_cleanup(self):
        from core.owner_erasure_fence import OwnerErasureFence

        shared_path = Path(self.temp.name) / "generation-owner-erasure.sqlite3"
        fence = OwnerErasureFence(shared_path)
        store = ConversationStore(
            Path(self.temp.name) / "generation-conversations.sqlite3",
            erasure_fence=fence,
        )
        conversation = store.create_conversation(owner_id=self.owner)
        store.append_message(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            role="user", content="start generation", idempotency_key="generation-user-1",
            generation_request_id="generation-1",
        )
        store.acquire_generation_lease(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            lease_token="generation-lease-1",
        )
        OwnerErasureFence(shared_path).create_tombstone(
            owner_id=self.owner, request_id="erase-generation",
        )

        # A late worker may finish its bookkeeping, but cannot mark its output
        # as completed after the owner-wide tombstone exists.
        self.assertTrue(store.finish_generation(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            request_id="generation-1", status="completed",
        ))
        with closing(sqlite3.connect(store.database_path)) as db:
            status = db.execute(
                "SELECT status FROM conversation_generation_runs WHERE owner_id=? AND request_id=?",
                (self.owner, "generation-1"),
            ).fetchone()[0]
        self.assertEqual(status, "cancelled")
        self.assertTrue(store.release_generation_lease(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            lease_token="generation-lease-1",
        ))

    def test_shared_tombstone_is_visible_to_live_generation_fence_checks(self):
        from core.owner_erasure_fence import OwnerErasureFence

        shared_path = Path(self.temp.name) / "live-generation-erasure.sqlite3"
        fence = OwnerErasureFence(shared_path)
        store = ConversationStore(
            Path(self.temp.name) / "live-generation-conversations.sqlite3",
            erasure_fence=fence,
        )
        store.create_conversation(owner_id=self.owner)
        self.assertFalse(store.is_owner_work_fenced(owner_id=self.owner))
        OwnerErasureFence(shared_path).create_tombstone(
            owner_id=self.owner, request_id="erase-live-generation"
        )
        self.assertTrue(store.is_owner_work_fenced(owner_id=self.owner))

    def test_shared_tombstone_fences_conversation_writes_and_keeps_cleanup_available(self):
        from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned

        shared_path = Path(self.temp.name) / "shared-owner-erasure.sqlite3"
        fence = OwnerErasureFence(shared_path)
        store = ConversationStore(
            Path(self.temp.name) / "shared-conversations.sqlite3",
            erasure_fence=fence,
        )
        conversation = store.create_conversation(owner_id=self.owner)
        store.append_message(
            owner_id=self.owner, conversation_id=conversation["conversation_id"],
            role="user", content="before erasure", idempotency_key="before-1",
        )

        # A tombstone created by another service/process must fence this store.
        other_fence_instance = OwnerErasureFence(shared_path)
        other_fence_instance.create_tombstone(owner_id=self.owner, request_id="erase-shared")

        with self.assertRaises(OwnerErasureTombstoned):
            store.create_conversation(owner_id=self.owner)
        with self.assertRaises(OwnerErasureTombstoned):
            store.append_message(
                owner_id=self.owner, conversation_id=conversation["conversation_id"],
                role="user", content="after erasure", idempotency_key="after-1",
            )
        with self.assertRaises(OwnerErasureTombstoned):
            store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation["conversation_id"],
                lease_token="late-worker",
            )

        # Cleanup remains possible after the tombstone so an erasure worker can drain.
        self.assertEqual(store.fence_owner_work(
            owner_id=self.owner, request_id="erase-shared"
        )["active_generation_leases"], 0)
        self.assertEqual(store.delete_all_owner_conversations(
            owner_id=self.owner, request_id="erase-shared"
        )["conversations_deleted"], 1)


if __name__ == "__main__":
    unittest.main()
