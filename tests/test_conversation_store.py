import tempfile
import unittest
import sqlite3
import hashlib
import json
from pathlib import Path

from core.conversation_store import (
    ConversationConflict,
    ConversationNotFound,
    ConversationStore,
)


class ConversationStoreTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = ConversationStore(Path(self.tempdir.name) / "conversations.sqlite3")
        self.owner = "user-123"
        self.other_owner = "user-456"
        self.conversation = self.store.create_conversation(owner_id=self.owner)

    def tearDown(self):
        self.tempdir.cleanup()

    def append(self, role, content, key, version):
        return self.store.append_message(
            owner_id=self.owner,
            conversation_id=self.conversation["conversation_id"],
            role=role,
            content=content,
            idempotency_key=key,
            expected_version=version,
        )

    def test_owner_erasure_fence_blocks_all_conversation_mutations_and_erases_after_drain(self):
        conversation_id = self.conversation["conversation_id"]
        lease = self.store.acquire_generation_lease(
            owner_id=self.owner, conversation_id=conversation_id,
            lease_token="pre-erasure-lease",
        )
        fence = self.store.fence_owner_work(
            owner_id=self.owner, request_id="erasure-request-2",
        )
        self.assertEqual(fence["active_generation_leases"], 1)
        self.assertTrue(self.store.is_owner_work_fenced(
            owner_id=self.owner, request_id="erasure-request-2",
        ))
        with self.assertRaises(ConversationConflict):
            self.store.create_conversation(owner_id=self.owner)
        with self.assertRaises(ConversationConflict):
            self.append("user", "must be blocked", "fenced-write", 0)
        with self.assertRaises(ConversationConflict):
            self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="new-lease",
            )
        self.assertIsNone(self.store.renew_generation_lease(
            owner_id=self.owner, conversation_id=conversation_id,
            lease_token="pre-erasure-lease",
        ))
        with self.assertRaises(ConversationConflict):
            self.store.archive_conversation(
                owner_id=self.owner, conversation_id=conversation_id,
            )
        with self.assertRaises(ConversationConflict):
            self.store.delete_conversation(
                owner_id=self.owner, conversation_id=conversation_id,
            )
        with self.assertRaises(PermissionError):
            with self.store.owner_work_write_guard(owner_id=self.owner):
                self.fail("fenced owner write guard must not yield")
        self.assertTrue(self.store.release_generation_lease(
            owner_id=self.owner, conversation_id=conversation_id,
            lease_token="pre-erasure-lease",
        ))
        outcome = self.store.delete_all_owner_conversations(
            owner_id=self.owner, request_id="erasure-request-2",
        )
        self.assertEqual(outcome["conversations_deleted"], 1)
        self.assertEqual(outcome["remaining_conversations"], 0)
        self.assertTrue(self.store.is_owner_work_fenced(owner_id=self.owner))

    def test_owner_erasure_fence_blocks_checkpoint_and_cancels_running_generation(self):
        conversation_id = self.conversation["conversation_id"]
        message = self.append("user", "start generation", "generation-start", 0)
        now = self.store._now()
        with self.store._connect() as db:
            db.execute(
                """INSERT INTO conversation_generation_runs
                   (generation_id, conversation_id, owner_id, request_id, user_message_id,
                    status, checkpoint, started_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'running', '{}', ?, ?)""",
                ("generation-1", conversation_id, self.owner, "request-1",
                 message["message"]["message_id"], now, now),
            )
        self.store.fence_owner_work(owner_id=self.owner, request_id="erasure-checkpoint")
        self.assertFalse(self.store.update_generation_checkpoint(
            owner_id=self.owner, conversation_id=conversation_id,
            request_id="request-1", checkpoint={"phase": "should-not-persist"},
        ))
        self.assertTrue(self.store.finish_generation(
            owner_id=self.owner, conversation_id=conversation_id,
            request_id="request-1", status="completed",
        ))
        with self.store._connect() as db:
            row = db.execute(
                "SELECT status, checkpoint FROM conversation_generation_runs WHERE generation_id=?",
                ("generation-1",),
            ).fetchone()
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["checkpoint"], "{}")

    def test_owner_erasure_fence_is_idempotent_but_request_bound(self):
        first = self.store.fence_owner_work(
            owner_id=self.owner, request_id="erasure-request-3",
        )
        second = self.store.fence_owner_work(
            owner_id=self.owner, request_id="erasure-request-3",
        )
        self.assertEqual(first["request_id"], second["request_id"])
        with self.assertRaises(ConversationConflict):
            self.store.fence_owner_work(
                owner_id=self.owner, request_id="different-erasure-request",
            )

    def test_create_append_and_list_preserve_sequence_and_version(self):
        user = self.append("user", "Hello Yuki", "user-1", 0)
        assistant = self.append("assistant", "Hello. How can I help?", "assistant-1", 1)
        self.assertEqual(user["version"], 1)
        self.assertEqual(assistant["version"], 2)
        messages = self.store.list_messages(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
        self.assertEqual([m["sequence"] for m in messages], [1, 2])

    def test_owner_scope_hides_conversation_and_messages(self):
        conversation_id = self.conversation["conversation_id"]
        with self.assertRaises(ConversationNotFound):
            self.store.get_conversation(owner_id=self.other_owner, conversation_id=conversation_id)
        with self.assertRaises(ConversationNotFound):
            self.store.list_messages(owner_id=self.other_owner, conversation_id=conversation_id)
        with self.assertRaises(ConversationNotFound):
            self.store.append_message(
                owner_id=self.other_owner, conversation_id=conversation_id,
                role="user", content="intrude", idempotency_key="x",
            )

    def test_optimistic_version_rejects_stale_writer(self):
        self.append("user", "First", "first", 0)
        with self.assertRaises(ConversationConflict):
            self.append("user", "Stale", "stale", 0)
        self.assertEqual(len(self.store.list_messages(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"]
        )), 1)

    def test_idempotent_replay_returns_existing_message(self):
        first = self.append("user", "Retry safely", "request-1", 0)
        replay = self.append("user", "Retry safely", "request-1", 0)
        self.assertTrue(first["created"])
        self.assertFalse(replay["created"])
        self.assertEqual(first["message"]["message_id"], replay["message"]["message_id"])
        with self.assertRaises(ConversationConflict):
            self.append("user", "Different payload", "request-1", 1)

    def test_conversation_history_is_paginated(self):
        for i in range(5):
            self.append("user", f"message {i}", f"key-{i}", i)
        latest = self.store.list_messages(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"], limit=2
        )
        after = self.store.list_messages(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            after_sequence=3, limit=2,
        )
        self.assertEqual([m["sequence"] for m in latest], [4, 5])
        self.assertEqual([m["sequence"] for m in after], [4, 5])

    def test_archive_hides_from_default_list_and_prevents_writes(self):
        self.store.archive_conversation(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual(self.store.list_conversations(owner_id=self.owner), [])
        self.assertEqual(len(self.store.list_conversations(
            owner_id=self.owner, include_archived=True
        )), 1)
        with self.assertRaises(ConversationConflict):
            self.append("user", "No longer writable", "after-archive", 0)

    def test_rejects_invalid_roles_content_and_versions(self):
        conversation_id = self.conversation["conversation_id"]
        for role, content, version in (
            ([], "x", 0), ("system", "x", 0), ("user", "", 0),
            ("user", "x", True), ("assistant", "x" * 24_001, 0),
        ):
            with self.subTest(role=role, version=version), self.assertRaises(ValueError):
                self.store.append_message(
                    owner_id=self.owner, conversation_id=conversation_id,
                    role=role, content=content, idempotency_key="invalid-" + str(version),
                    expected_version=version,
                )

    def test_title_is_derived_from_first_user_message(self):
        result = self.append("user", "  A concise   title  ", "title", 0)
        conversation = self.store.get_conversation(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual(conversation["title"], "A concise title")

    def test_list_conversations_is_owner_scoped_and_limited(self):
        self.store.create_conversation(owner_id=self.other_owner, title="Private")
        self.assertEqual(len(self.store.list_conversations(owner_id=self.owner)), 1)
        with self.assertRaises(ValueError):
            self.store.list_conversations(owner_id=self.owner, limit=101)



    def test_user_message_and_generation_run_are_created_atomically(self):
        result = self.store.append_message(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            role="user", content="Recover me", idempotency_key="recover-1",
            expected_version=0, generation_request_id="recover-1",
        )
        self.assertTrue(result["created"])
        pending = self.store.list_interrupted_generations(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["request_id"], "recover-1")
        self.assertEqual(pending[0]["status"], "running")

    def test_generation_checkpoint_is_bounded_and_terminal_state_is_immutable(self):
        self.store.append_message(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            role="user", content="Checkpoint me", idempotency_key="checkpoint-1",
            expected_version=0, generation_request_id="checkpoint-1",
        )
        self.assertTrue(self.store.update_generation_checkpoint(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            request_id="checkpoint-1", checkpoint={"phase": "model_running", "turn": 1},
        ))
        self.assertTrue(self.store.finish_generation(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            request_id="checkpoint-1", status="interrupted",
        ))
        self.assertFalse(self.store.finish_generation(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            request_id="checkpoint-1", status="completed",
        ))
        self.assertEqual(self.store.list_interrupted_generations(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"]
        ), [])
        with self.assertRaises(ValueError):
            self.store.update_generation_checkpoint(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
                request_id="checkpoint-1", checkpoint={"payload": "x" * 5000},
            )

    def test_generation_records_are_owner_scoped(self):
        self.store.append_message(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            role="user", content="Private generation", idempotency_key="private-1",
            expected_version=0, generation_request_id="private-1",
        )
        self.assertEqual(self.store.list_interrupted_generations(
            owner_id=self.other_owner, conversation_id=self.conversation["conversation_id"]
        ), [])


    def test_generation_lease_rejects_concurrent_claim_and_releases_by_token(self):
        conversation_id = self.conversation["conversation_id"]
        first = self.store.acquire_generation_lease(
            owner_id=self.owner, conversation_id=conversation_id,
            lease_token="worker-one", ttl_seconds=30,
        )
        self.assertGreater(first["expires_at"], 0)
        with self.assertRaises(ConversationConflict):
            self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="worker-two", ttl_seconds=30,
            )
        self.assertFalse(self.store.release_generation_lease(
            owner_id=self.owner, conversation_id=conversation_id,
            lease_token="worker-two",
        ))
        self.assertTrue(self.store.release_generation_lease(
            owner_id=self.owner, conversation_id=conversation_id,
            lease_token="worker-one",
        ))
        self.assertFalse(self.store.release_generation_lease(
            owner_id=self.owner, conversation_id=conversation_id,
            lease_token="worker-one",
        ))

    def test_expired_lease_can_be_reclaimed_without_old_token_releasing_new_lease(self):
        from unittest.mock import patch

        conversation_id = self.conversation["conversation_id"]
        with patch("core.conversation_store.time.time", return_value=100.0):
            self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="stale-worker", ttl_seconds=5,
            )
        with patch("core.conversation_store.time.time", return_value=106.0):
            replacement = self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="replacement-worker", ttl_seconds=30,
            )
            self.assertEqual(replacement["expires_at"], 136.0)
            self.assertFalse(self.store.release_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="stale-worker",
            ))
            self.assertTrue(self.store.release_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="replacement-worker",
            ))


    def test_live_generation_lease_can_be_renewed_by_its_owner_token(self):
        from unittest.mock import patch

        conversation_id = self.conversation["conversation_id"]
        with patch("core.conversation_store.time.time", return_value=200.0):
            initial = self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="active-worker", ttl_seconds=10,
            )
        with patch("core.conversation_store.time.time", return_value=205.0):
            renewed = self.store.renew_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="active-worker", ttl_seconds=30,
            )
        self.assertEqual(initial["expires_at"], 210.0)
        self.assertEqual(renewed["expires_at"], 235.0)

    def test_expired_or_superseded_worker_cannot_renew_generation_lease(self):
        from unittest.mock import patch

        conversation_id = self.conversation["conversation_id"]
        with patch("core.conversation_store.time.time", return_value=300.0):
            self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="old-worker", ttl_seconds=5,
            )
        with patch("core.conversation_store.time.time", return_value=306.0):
            self.assertIsNone(self.store.renew_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="old-worker", ttl_seconds=30,
            ))
            self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="new-worker", ttl_seconds=30,
            )
            self.assertIsNone(self.store.renew_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="old-worker", ttl_seconds=60,
            ))
            self.assertEqual(
                self.store.renew_generation_lease(
                    owner_id=self.owner, conversation_id=conversation_id,
                    lease_token="new-worker", ttl_seconds=60,
                )["expires_at"],
                366.0,
            )


    def test_assistant_persistence_requires_current_live_lease_when_fenced(self):
        from unittest.mock import patch

        conversation_id = self.conversation["conversation_id"]
        with patch("core.conversation_store.time.time", return_value=400.0):
            self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="current-worker", ttl_seconds=10,
            )
            with self.assertRaisesRegex(ConversationConflict, "lease is no longer owned"):
                self.store.append_message(
                    owner_id=self.owner, conversation_id=conversation_id,
                    role="assistant", content="Stale response",
                    idempotency_key="assistant:stale", expected_version=0,
                    lease_token="stale-worker",
                )
            accepted = self.store.append_message(
                owner_id=self.owner, conversation_id=conversation_id,
                role="assistant", content="Current response",
                idempotency_key="assistant:current", expected_version=0,
                lease_token="current-worker",
            )
            self.assertTrue(accepted["created"])
            self.assertEqual(accepted["message"]["content"], "Current response")

    def test_expired_lease_cannot_persist_assistant_even_before_reclaim(self):
        from unittest.mock import patch

        conversation_id = self.conversation["conversation_id"]
        with patch("core.conversation_store.time.time", return_value=500.0):
            self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="expired-worker", ttl_seconds=5,
            )
        with patch("core.conversation_store.time.time", return_value=506.0):
            with self.assertRaisesRegex(ConversationConflict, "lease is no longer owned"):
                self.store.append_message(
                    owner_id=self.owner, conversation_id=conversation_id,
                    role="assistant", content="Expired response",
                    idempotency_key="assistant:expired", expected_version=0,
                    lease_token="expired-worker",
                )


    def test_assistant_citations_round_trip_and_are_owner_scoped(self):
        self.append("user", "Find the deployment notes", "citation-user", 0)
        citation = {
            "reference": "[K1]",
            "citation_id": "",
            "source_id": "source-1",
            "source": "docs/deployment.md",
            "generation_id": "generation-1",
            "content_sha256": "b" * 64,
            "chunk_id": "chunk-1",
            "chunk_sha256": "c" * 64,
            "chunk_ordinal": 0,
            "byte_start": 0,
            "byte_end": 10,
            "parser_id": "markdown",
            "parser_version": "1",
            "chunker_id": "paragraph",
            "chunker_version": "1",
        }
        identity = {
            "format": "yuki-knowledge-citation-v1",
            "source_id": citation["source_id"],
            "generation_id": citation["generation_id"],
            "content_sha256": citation["content_sha256"],
            "chunk_id": citation["chunk_id"],
            "chunk_sha256": citation["chunk_sha256"],
            "byte_start": citation["byte_start"],
            "byte_end": citation["byte_end"],
        }
        citation["citation_id"] = hashlib.sha256(json.dumps(
            identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")).hexdigest()
        result = self.store.append_message(
            owner_id=self.owner,
            conversation_id=self.conversation["conversation_id"],
            role="assistant",
            content="The deployment note says ... [K1]",
            idempotency_key="citation-assistant",
            expected_version=1,
            citations=[citation],
        )
        self.assertEqual(result["message"]["citations"], [citation])
        history = self.store.list_messages(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual(history[-1]["citations"], [citation])

    def test_citations_are_rejected_on_user_messages_and_when_malformed(self):
        with self.assertRaises(ValueError):
            self.store.append_message(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
                role="user", content="hello", idempotency_key="bad-user-cite",
                citations=[{"reference": "[K1]", "citation_id": "a" * 64, "source": "x"}],
            )
        with self.assertRaises(ValueError):
            self.store.append_message(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
                role="assistant", content="hello", idempotency_key="bad-assistant-cite",
                citations=[{"reference": "[K2]", "citation_id": "not-a-digest", "source": "x"}],
            )



    def test_citation_storage_rejects_unbound_fields_and_tampered_provenance(self):
        self.append("user", "Find deployment notes", "citation-schema-user", 0)
        citation = {
            "reference": "[K1]", "citation_id": "a" * 64,
            "source_id": "source-1", "source": "docs/deployment.md",
            "generation_id": "generation-1", "content_sha256": "b" * 64,
            "chunk_id": "chunk-1", "chunk_sha256": "c" * 64,
            "chunk_ordinal": 0, "byte_start": 0, "byte_end": 10,
            "parser_id": "markdown", "parser_version": "1",
            "chunker_id": "paragraph", "chunker_version": "1",
        }
        with self.assertRaisesRegex(ValueError, "provenance digest"):
            self.store.append_message(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
                role="assistant", content="Answer [K1]", idempotency_key="tampered-citation",
                expected_version=1, citations=[citation],
            )
        citation["unexpected"] = "untrusted metadata"
        with self.assertRaisesRegex(ValueError, "schema"):
            self.store.append_message(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
                role="assistant", content="Answer [K1]", idempotency_key="extra-citation-field",
                expected_version=1, citations=[citation],
            )

    def test_citation_storage_rejects_noncanonical_source_paths(self):
        self.append("user", "Find deployment notes", "citation-path-user", 0)
        citation = {
            "reference": "[K1]", "citation_id": "a" * 64,
            "source_id": "source-1", "source": "../secrets.md",
            "generation_id": "generation-1", "content_sha256": "b" * 64,
            "chunk_id": "chunk-1", "chunk_sha256": "c" * 64,
            "chunk_ordinal": 0, "byte_start": 0, "byte_end": 10,
            "parser_id": "markdown", "parser_version": "1",
            "chunker_id": "paragraph", "chunker_version": "1",
        }
        with self.assertRaisesRegex(ValueError, "canonical"):
            self.store.append_message(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
                role="assistant", content="Answer [K1]", idempotency_key="traversal-citation",
                expected_version=1, citations=[citation],
            )

    def test_existing_conversation_database_gets_additive_citation_column(self):
        path = Path(self.tempdir.name) / "legacy-conversations.sqlite3"
        db = sqlite3.connect(path)
        db.execute("""
            CREATE TABLE conversation_messages (
                message_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        db.commit()
        db.close()
        migrated = ConversationStore(path)
        with migrated._connect() as connection:
            columns = {row["name"] for row in connection.execute(
                "PRAGMA table_info(conversation_messages)"
            )}
        self.assertIn("citations_json", columns)


if __name__ == "__main__":
    unittest.main()
