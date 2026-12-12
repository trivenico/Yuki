import tempfile
import time
import unittest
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

    def test_message_verification_provenance_is_validated_and_persisted(self):
        verification = {
            "schema": "yuki.verification-provenance.v1",
            "citation_integrity": "passed",
            "independent_verifier": "accepted",
            "semantic_entailment": "not_proven",
            "reason": "verified",
        }
        result = self.store.append_message(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            role="assistant", content="Evidence-backed answer.",
            idempotency_key="verified-answer", expected_version=0,
            verification=verification,
        )
        self.assertEqual(result["message"]["verification"], verification)
        listed = self.store.list_messages(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
        )
        self.assertEqual(listed[0]["verification"], verification)
        replay = self.store.append_message(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            role="assistant", content="Evidence-backed answer.",
            idempotency_key="verified-answer", expected_version=0,
        )
        self.assertFalse(replay["created"])
        self.assertEqual(replay["message"]["verification"], verification)

    def test_assistant_without_provenance_is_explicitly_marked_legacy_unverified(self):
        result = self.store.append_message(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            role="assistant", content="Older path answer.",
            idempotency_key="legacy-answer", expected_version=0,
        )
        self.assertEqual(result["message"]["verification"]["reason"], "legacy_metadata_missing")
        self.assertEqual(result["message"]["verification"]["semantic_entailment"], "not_proven")

    def test_user_message_cannot_receive_verification_provenance(self):
        with self.assertRaises(ValueError):
            self.store.append_message(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
                role="user", content="Question", idempotency_key="user-with-verification",
                expected_version=0, verification={
                    "schema": "yuki.verification-provenance.v1",
                    "citation_integrity": "not_run",
                    "independent_verifier": "not_run",
                    "semantic_entailment": "not_proven",
                    "reason": "direct_application_response",
                },
            )
    def test_message_verification_rejects_claim_of_semantic_proof(self):
        invalid = {
            "schema": "yuki.verification-provenance.v1",
            "citation_integrity": "passed",
            "independent_verifier": "accepted",
            "semantic_entailment": "proven",
            "reason": "verified",
        }
        with self.assertRaises(ValueError):
            self.store.append_message(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
                role="assistant", content="Must reject proof claim.",
                idempotency_key="invalid-verification", expected_version=0,
                verification=invalid,
            )

    def test_existing_message_table_receives_additive_verification_migration(self):
        import sqlite3
        legacy_path = Path(self.tempdir.name) / "legacy.sqlite3"
        with sqlite3.connect(legacy_path) as db:
            db.execute(
                "CREATE TABLE conversation_messages ("
                "message_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, "
                "sequence INTEGER NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, "
                "idempotency_key TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
        migrated = ConversationStore(legacy_path)
        with migrated._connect() as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(conversation_messages)")}
        self.assertIn("verification_json", columns)
        self.assertIn("verification_answer_sha256", columns)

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

    def test_memory_operation_receipt_is_durable_and_never_reclaimed(self):
        conversation_id = self.conversation["conversation_id"]
        self.store.append_message(
            owner_id=self.owner, conversation_id=conversation_id,
            role="user", content="remember detail", idempotency_key="memory-op-request",
            expected_version=0, generation_request_id="memory-op-request",
        )
        self.store.acquire_generation_lease(
            owner_id=self.owner, conversation_id=conversation_id,
            lease_token="memory-op-lease", ttl_seconds=30,
        )
        first = self.store.begin_memory_operation(
            owner_id=self.owner, conversation_id=conversation_id,
            request_id="memory-op-request", operation="remember",
            fingerprint="a" * 64, lease_token="memory-op-lease",
        )
        self.assertTrue(first["created"])
        self.assertEqual(first["status"], "started")
        replay = self.store.begin_memory_operation(
            owner_id=self.owner, conversation_id=conversation_id,
            request_id="memory-op-request", operation="remember",
            fingerprint="a" * 64, lease_token="memory-op-lease",
        )
        self.assertFalse(replay["created"])
        self.assertEqual(replay["status"], "started")
        with self.assertRaisesRegex(ConversationConflict, "different content"):
            self.store.begin_memory_operation(
                owner_id=self.owner, conversation_id=conversation_id,
                request_id="memory-op-request", operation="remember",
                fingerprint="b" * 64, lease_token="memory-op-lease",
            )
        completed = self.store.finish_memory_operation(
            owner_id=self.owner, conversation_id=conversation_id,
            request_id="memory-op-request", status="completed",
            result={"changed": True}, lease_token="memory-op-lease",
        )
        self.assertEqual(completed, {"status": "completed", "result": {"changed": True}})
        fetched = self.store.get_memory_operation(
            owner_id=self.owner, conversation_id=conversation_id,
            request_id="memory-op-request",
        )
        self.assertEqual(fetched["status"], "completed")
        self.assertEqual(fetched["result"], {"changed": True})

    def test_tool_recovery_status_is_owner_scoped_and_malformed_checkpoint_fails_closed(self):
        conversation_id = self.conversation["conversation_id"]
        request_id = "tool-recovery-store-request"
        user = self.store.append_message(
            owner_id=self.owner, conversation_id=conversation_id,
            role="user", content="run approved tool", idempotency_key=request_id,
            expected_version=0, generation_request_id=request_id,
        )
        self.store.update_generation_checkpoint(
            owner_id=self.owner, conversation_id=conversation_id, request_id=request_id,
            checkpoint={"tool_recovery": {
                "state": "operator_review_required", "call_count": 1,
                "completed_count": 0, "recoverable_result_count": 0,
                "prepared_count": 0, "claimed_count": 0,
                "started_count": 1, "unknown_count": 0,
                "automatic_replay": False,
            }},
        )
        self.store.finish_generation(
            owner_id=self.owner, conversation_id=conversation_id,
            request_id=request_id, status="interrupted",
        )
        records = self.store.list_tool_recovery_status(
            owner_id=self.owner, conversation_id=conversation_id,
        )
        self.assertEqual(records[0]["state"], "operator_review_required")
        self.assertEqual(records[0]["counts"]["started_count"], 1)
        self.assertFalse(records[0]["automatic_replay"])
        with self.assertRaises(ConversationNotFound):
            self.store.list_tool_recovery_status(
                owner_id=self.other_owner, conversation_id=conversation_id,
            )
    def test_expired_generation_lease_cannot_finalize_memory_receipt(self):
        conversation_id = self.conversation["conversation_id"]
        self.store.append_message(
            owner_id=self.owner, conversation_id=conversation_id,
            role="user", content="remember detail", idempotency_key="expired-memory-request",
            expected_version=0, generation_request_id="expired-memory-request",
        )
        self.store.acquire_generation_lease(
            owner_id=self.owner, conversation_id=conversation_id,
            lease_token="expired-memory-lease", ttl_seconds=30,
        )
        self.store.begin_memory_operation(
            owner_id=self.owner, conversation_id=conversation_id,
            request_id="expired-memory-request", operation="remember",
            fingerprint="e" * 64, lease_token="expired-memory-lease",
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE conversation_generation_leases SET expires_at=? WHERE conversation_id=?",
                (time.time() - 1, conversation_id),
            )
        with self.assertRaisesRegex(ConversationConflict, "lease is no longer owned"):
            self.store.finish_memory_operation(
                owner_id=self.owner, conversation_id=conversation_id,
                request_id="expired-memory-request", status="completed",
                result={"changed": True}, lease_token="expired-memory-lease",
            )
        receipt = self.store.get_memory_operation(
            owner_id=self.owner, conversation_id=conversation_id,
            request_id="expired-memory-request",
        )
        self.assertEqual(receipt["status"], "started")
        self.assertIsNone(receipt["result"])

    def test_generation_request_idempotency_binds_execution_context(self):
        conversation_id = self.conversation["conversation_id"]
        first = self.store.append_message(
            owner_id=self.owner, conversation_id=conversation_id,
            role="user", content="Summarize this task", idempotency_key="request-identity",
            expected_version=0, generation_request_id="request-identity",
            request_fingerprint="a" * 64,
        )
        self.assertTrue(first["created"])
        replay = self.store.append_message(
            owner_id=self.owner, conversation_id=conversation_id,
            role="user", content="Summarize this task", idempotency_key="request-identity",
            expected_version=0, generation_request_id="request-identity",
            request_fingerprint="a" * 64,
        )
        self.assertFalse(replay["created"])
        with self.assertRaisesRegex(ConversationConflict, "different execution context"):
            self.store.append_message(
                owner_id=self.owner, conversation_id=conversation_id,
                role="user", content="Summarize this task", idempotency_key="request-identity",
                expected_version=0, generation_request_id="request-identity",
                request_fingerprint="b" * 64,
            )

    def test_generation_checkpoint_and_finish_require_current_lease_when_fenced(self):
        from unittest.mock import patch

        conversation_id = self.conversation["conversation_id"]
        self.store.append_message(
            owner_id=self.owner, conversation_id=conversation_id,
            role="user", content="Recover safely", idempotency_key="fenced-generation",
            expected_version=0, generation_request_id="fenced-generation",
        )
        with patch("core.conversation_store.time.time", return_value=500.0):
            self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="old-worker", ttl_seconds=5,
            )
            self.assertTrue(self.store.update_generation_checkpoint(
                owner_id=self.owner, conversation_id=conversation_id,
                request_id="fenced-generation", checkpoint={"phase": "model_running"},
                lease_token="old-worker",
            ))
        with patch("core.conversation_store.time.time", return_value=506.0):
            self.store.acquire_generation_lease(
                owner_id=self.owner, conversation_id=conversation_id,
                lease_token="replacement-worker", ttl_seconds=30,
            )
            with self.assertRaisesRegex(ConversationConflict, "checkpoint was not persisted"):
                self.store.update_generation_checkpoint(
                    owner_id=self.owner, conversation_id=conversation_id,
                    request_id="fenced-generation", checkpoint={"phase": "stale_worker"},
                    lease_token="old-worker",
                )
            with self.assertRaisesRegex(ConversationConflict, "not finalized"):
                self.store.finish_generation(
                    owner_id=self.owner, conversation_id=conversation_id,
                    request_id="fenced-generation", status="failed",
                    lease_token="old-worker",
                )
            self.assertTrue(self.store.finish_generation(
                owner_id=self.owner, conversation_id=conversation_id,
                request_id="fenced-generation", status="interrupted",
                lease_token="replacement-worker",
            ))
        self.assertEqual(self.store.list_interrupted_generations(
            owner_id=self.owner, conversation_id=conversation_id,
        ), [])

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

    def test_explicit_message_claims_require_exact_owned_message_and_are_immutable(self):
        conversation_id = self.conversation["conversation_id"]
        user = self.append("user", "The service may be degraded.", "claim-source", 0)
        message_id = user["message"]["message_id"]
        claims = [{
            "claim_key": "service.status",
            "claim_value": "degraded",
            "text": "Operator-confirmed degraded status.",
        }]
        created = self.store.record_message_claims(
            owner_id=self.owner, conversation_id=conversation_id,
            message_id=message_id, claims=claims,
        )
        self.assertTrue(created["created"])
        replay = self.store.record_message_claims(
            owner_id=self.owner, conversation_id=conversation_id,
            message_id=message_id, claims=claims,
        )
        self.assertFalse(replay["created"])
        self.assertEqual(
            self.store.list_message_claims(
                owner_id=self.owner, conversation_id=conversation_id,
                message_ids=[message_id],
            ),
            ({
                "claim_key": "service.status",
                "claim_value": "degraded",
                "text": "Operator-confirmed degraded status.",
                "source_record_id": message_id,
                "source_sequence": 1,
            },),
        )
        with self.assertRaises(ConversationConflict):
            self.store.record_message_claims(
                owner_id=self.owner, conversation_id=conversation_id,
                message_id=message_id,
                claims=[{
                    "claim_key": "service.status",
                    "claim_value": "healthy",
                    "text": "Changed claim must not overwrite provenance.",
                }],
            )

    def test_explicit_message_claims_reject_cross_owner_and_cross_conversation_reads(self):
        conversation_id = self.conversation["conversation_id"]
        user = self.append("user", "The service may be degraded.", "claim-source", 0)
        message_id = user["message"]["message_id"]
        claims = [{
            "claim_key": "service.status", "claim_value": "degraded",
            "text": "Operator-confirmed degraded status.",
        }]
        with self.assertRaises(ConversationNotFound):
            self.store.record_message_claims(
                owner_id=self.other_owner, conversation_id=conversation_id,
                message_id=message_id, claims=claims,
            )
        other_conversation = self.store.create_conversation(owner_id=self.owner)
        with self.assertRaises(ConversationNotFound):
            self.store.record_message_claims(
                owner_id=self.owner,
                conversation_id=other_conversation["conversation_id"],
                message_id=message_id, claims=claims,
            )
        self.assertEqual(
            self.store.list_message_claims(
                owner_id=self.other_owner, conversation_id=conversation_id,
                message_ids=[message_id],
            ),
            (),
        )

    def test_explicit_message_claims_reject_untrusted_metadata_and_bound_reads(self):
        conversation_id = self.conversation["conversation_id"]
        user = self.append("user", "The service may be degraded.", "claim-source", 0)
        message_id = user["message"]["message_id"]
        with self.assertRaises(ValueError):
            self.store.record_message_claims(
                owner_id=self.owner, conversation_id=conversation_id,
                message_id=message_id,
                claims=[{
                    "claim_key": "service.status", "claim_value": "degraded",
                    "text": "status", "source": "owner_memory",
                }],
            )
        with self.assertRaises(ValueError):
            self.store.list_message_claims(
                owner_id=self.owner, conversation_id=conversation_id,
                message_ids=[message_id] * 201,
            )


    def test_history_exposes_memory_receipt_status_only_on_matching_assistant_message(self):
        cases = (
            ("remember", "completed", {"changed": True}, "saved"),
            ("remember", "completed", {"changed": False}, "not_saved"),
            ("forget", "completed", {"changed": True}, "forget"),
            ("correct", "completed", {"changed": False}, "not_found"),
            ("remember", "unknown", None, "outcome_unknown"),
            ("remember", "started", None, "outcome_unknown"),
        )
        for index, (operation, receipt_status, result, expected_status) in enumerate(cases):
            with self.subTest(operation=operation, receipt_status=receipt_status, expected=expected_status):
                conversation = self.store.create_conversation(owner_id=self.owner)
                conversation_id = conversation["conversation_id"]
                request_id = f"history-memory-{index}"
                lease_token = f"history-lease-{index}"
                user = self.store.append_message(
                    owner_id=self.owner, conversation_id=conversation_id,
                    role="user", content="Update memory",
                    idempotency_key=request_id, expected_version=0,
                    generation_request_id=request_id,
                )
                self.store.acquire_generation_lease(
                    owner_id=self.owner, conversation_id=conversation_id,
                    lease_token=lease_token, ttl_seconds=30,
                )
                self.store.begin_memory_operation(
                    owner_id=self.owner, conversation_id=conversation_id,
                    request_id=request_id, operation=operation,
                    fingerprint="b" * 64, lease_token=lease_token,
                )
                if receipt_status != "started":
                    self.store.finish_memory_operation(
                        owner_id=self.owner, conversation_id=conversation_id,
                        request_id=request_id, status=receipt_status,
                        result=result, lease_token=lease_token,
                    )
                self.store.append_message(
                    owner_id=self.owner, conversation_id=conversation_id,
                    role="assistant", content="Memory operation processed.",
                    idempotency_key="assistant:" + request_id,
                    expected_version=user["version"], lease_token=lease_token,
                )
                history = self.store.list_messages(
                    owner_id=self.owner, conversation_id=conversation_id,
                )
                self.assertNotIn("memory_status", history[0])
                self.assertEqual(history[1]["memory_status"], expected_status)
                self.store.release_generation_lease(
                    owner_id=self.owner, conversation_id=conversation_id,
                    lease_token=lease_token,
                )


if __name__ == "__main__":
    unittest.main()



    def test_persisted_verification_corruption_has_integrity_error_type(self):
        from core.conversation_store import ConversationIntegrityError
        import sqlite3

        verification = {
            "schema": "yuki.verification-provenance.v1",
            "citation_integrity": "passed",
            "independent_verifier": "accepted",
            "semantic_entailment": "not_proven",
            "reason": "independent_verifier_accepted",
        }
        result = self.store.append_message(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            role="assistant", content="Original",
            idempotency_key="integrity-error-type", expected_version=0,
            verification=verification,
        )
        with sqlite3.connect(self.store.database_path) as db:
            db.execute(
                "UPDATE conversation_messages SET content=? WHERE message_id=?",
                ("Altered", result["message"]["message_id"]),
            )
        with self.assertRaises(ConversationIntegrityError):
            self.store.list_messages(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            )

    def test_persisted_verification_is_bound_to_exact_answer_content():
        import sqlite3

        verification = {
            "schema": "yuki.verification-provenance.v1",
            "citation_integrity": "passed",
            "independent_verifier": "accepted",
            "semantic_entailment": "not_proven",
            "reason": "independent_verifier_accepted",
        }
        result = self.store.append_message(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            role="assistant", content="The original answer.",
            idempotency_key="bound-verification", expected_version=0,
            verification=verification,
        )
        self.assertEqual(result["message"]["verification"], verification)
        with self.store._connect() as db:
            db.execute(
                "UPDATE conversation_messages SET content=? WHERE message_id=?",
                ("A substituted answer.", result["message"]["message_id"]),
            )
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.store.list_messages(
                owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            )


    def test_pre_binding_verification_metadata_is_downgraded_on_read():
        verification = {
            "schema": "yuki.verification-provenance.v1",
            "citation_integrity": "passed",
            "independent_verifier": "accepted",
            "semantic_entailment": "not_proven",
            "reason": "independent_verifier_accepted",
        }
        result = self.store.append_message(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
            role="assistant", content="Legacy verified answer.",
            idempotency_key="legacy-unbound-verification", expected_version=0,
            verification=verification,
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE conversation_messages SET verification_answer_sha256=NULL WHERE message_id=?",
                (result["message"]["message_id"],),
            )
        history = self.store.list_messages(
            owner_id=self.owner, conversation_id=self.conversation["conversation_id"],
        )
        self.assertEqual(history[0]["verification"]["reason"], "legacy_metadata_missing")
        self.assertEqual(history[0]["verification"]["independent_verifier"], "not_run")
