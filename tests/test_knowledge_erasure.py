from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.account_erasure_coordinator import AccountErasureCoordinator
from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES, ErasureConflict
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationStore
from knowledge.erasure import (
    KnowledgeCoreErasureService,
    KnowledgeErasureError,
    assert_owner_not_erased,
)
from knowledge.sqlite_authorization import KnowledgeAuthorizationRepository
from knowledge.sqlite_authorization_management import (
    KnowledgeAuthorizationManagementError,
    KnowledgeAuthorizationManager,
)
from knowledge.sqlite_generation_repository import (
    KnowledgeGenerationError,
    KnowledgeGenerationRepository,
)
from knowledge.sqlite_repository import initialize_knowledge_schema
from knowledge.sqlite_retrieval_repository import KnowledgeRetrievalRepository


class MutableFence:
    def __init__(self):
        self.allowed = set()

    def is_owner_work_fenced(self, *, owner_id, request_id=None):
        return (owner_id, request_id) in self.allowed or (owner_id, None) in self.allowed


class KnowledgeCoreErasureTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("PRAGMA foreign_keys=ON")
        initialize_knowledge_schema(self.db)
        self.fence = MutableFence()
        self.owner = "owner-a"
        self.request_id = "knowledge-erasure-request-a"
        self.service = KnowledgeCoreErasureService(
            self.db, work_fence_store=self.fence,
        )
        self._insert_owner_source(self.owner, "scope-a", "workspace-a", "source-a")
        self._insert_owner_source("owner-b", "scope-b", "workspace-b", "source-b")
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _insert_owner_source(self, owner, scope, workspace, source):
        now = "2026-12-16T00:00:00Z"
        self.db.execute(
            "INSERT INTO knowledge_scopes VALUES (?,?,?,?,?,?,?)",
            (scope, owner, workspace, "policy-v1", "active", now, now),
        )
        self.db.execute(
            "INSERT INTO knowledge_sources VALUES (?,?,?,?,?,?,?,?,?)",
            (source, scope, owner, workspace, "docs/private.md", "identity-v1",
             "pending", now, now),
        )
        self.db.execute(
            "INSERT INTO knowledge_workspace_memberships VALUES (?,?,?,?,?,?)",
            (workspace, owner, "owner", "active", now, now),
        )
        self.db.execute(
            "INSERT INTO knowledge_source_grants VALUES (?,?,?,?,?,?,?,?,?)",
            ("grant-" + source, source, scope, workspace, owner,
             "knowledge:read", "active", now, now),
        )
        generation = "generation-" + source
        self.db.execute(
            """INSERT INTO knowledge_generations
               (generation_id,source_id,scope_id,content_sha256,manifest_sha256,
                parser_id,parser_version,chunker_id,chunker_version,state,chunk_count,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (generation, source, scope, "a" * 64, "b" * 64, "plain", "1",
             "fixed", "1", "staging", 1, now),
        )
        self.db.execute(
            """INSERT INTO knowledge_generation_inputs
               (generation_id,source_id,scope_id,relative_path,source_file_identity,
                source_byte_count,expected_generation_id,expected_file_identity,manifest_version)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (generation, source, scope, "docs/private.md", "identity-v1",
             5, None, "identity-v1", 1),
        )
        chunk = "chunk-" + source
        chunk_text = "alpha private knowledge"
        self.db.execute(
            """INSERT INTO knowledge_chunks
               (chunk_id,source_id,scope_id,generation_id,ordinal,text,text_sha256,
                byte_start,byte_end,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (chunk, source, scope, generation, 0, chunk_text,
             hashlib.sha256(chunk_text.encode()).hexdigest(), 0, 5, now),
        )
        self.db.execute(
            "INSERT INTO knowledge_terms VALUES (?,?,?,?,?,?)",
            (scope, source, generation, chunk, "alpha", 1),
        )
        self.db.execute(
            "INSERT INTO knowledge_source_activation VALUES (?,?,?,?)",
            (source, scope, generation, now),
        )
        self.db.execute(
            "UPDATE knowledge_sources SET status='active' WHERE source_id=?",
            (source,),
        )
        self.db.execute(
            """INSERT INTO knowledge_authorization_audit
               VALUES (?,?,?,?,?,?,?)""",
            ("audit-" + source, owner, workspace, "knowledge:read",
             source, "allowed", now),
        )

    def _fence(self):
        self.fence.allowed.add((self.owner, self.request_id))

    def test_service_preserves_sqlite_row_factory_when_sharing_repository_connection(self):
        db = sqlite3.connect(":memory:")
        db.execute("PRAGMA foreign_keys=ON")
        initialize_knowledge_schema(db)
        db.row_factory = sqlite3.Row
        service = KnowledgeCoreErasureService(db, work_fence_store=self.fence)
        self.assertIs(db.row_factory, sqlite3.Row)
        self.assertFalse(db.in_transaction)
        db.close()

    def test_erasure_requires_exact_durable_work_fence(self):
        with self.assertRaisesRegex(KnowledgeErasureError, "matching_owner_work_fence_required"):
            self.service.erase_owner(self.owner, request_id=self.request_id)
        self.assertEqual(self.db.execute(
            "SELECT status FROM knowledge_sources WHERE source_id='source-a'"
        ).fetchone()[0], "active")
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM yuki_knowledge_owner_erasure"
        ).fetchone())

    def test_erasure_removes_indexed_data_and_access_but_preserves_other_owner(self):
        self._fence()
        result = self.service.erase_owner(self.owner, request_id=self.request_id)
        self.assertTrue(result["verified"])
        self.assertTrue(result["original_files_preserved"])
        self.assertEqual((result["scope_count"], result["source_count"]), (1, 1))
        for table in (
            "knowledge_sources", "knowledge_generations", "knowledge_source_activation",
            "knowledge_chunks", "knowledge_terms", "knowledge_generation_inputs",
        ):
            self.assertIsNone(self.db.execute(
                f"SELECT 1 FROM {table} WHERE source_id='source-a' LIMIT 1"
            ).fetchone(), table)
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM knowledge_workspace_memberships WHERE user_id='owner-a'"
        ).fetchone())
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM knowledge_source_grants WHERE user_id='owner-a'"
        ).fetchone())
        scope = self.db.execute(
            "SELECT owner_id,workspace_id,policy_version,status "
            "FROM knowledge_scopes WHERE scope_id='scope-a'"
        ).fetchone()
        self.assertNotEqual(scope[0], self.owner)
        self.assertNotEqual(scope[1], "workspace-a")
        self.assertEqual((scope[2], scope[3]), ("erased", "deleted"))
        tombstone = self.db.execute(
            "SELECT source_id,content_sha256,reason,completed_at "
            "FROM knowledge_deletion_tombstones WHERE scope_id='scope-a'"
        ).fetchone()
        self.assertTrue(tombstone[0].startswith("erased-source:"))
        self.assertIsNone(tombstone[1])
        self.assertEqual(tombstone[2], "account_erasure")
        self.assertIsNotNone(tombstone[3])
        # Audit retention belongs to the separate logs_and_audit stage.
        self.assertIsNotNone(self.db.execute(
            "SELECT 1 FROM knowledge_authorization_audit WHERE event_id='audit-source-a'"
        ).fetchone())
        # The other owner's source and its full derived index remain intact.
        self.assertIsNotNone(self.db.execute(
            "SELECT 1 FROM knowledge_chunks WHERE source_id='source-b'"
        ).fetchone())
        self.assertIsNotNone(self.db.execute(
            "SELECT 1 FROM knowledge_workspace_memberships WHERE user_id='owner-b'"
        ).fetchone())
        with self.assertRaisesRegex(KnowledgeErasureError, "owner_knowledge_erased"):
            assert_owner_not_erased(self.db, self.owner)

    def test_erasure_is_idempotent_for_same_request_and_rejects_another_request(self):
        self._fence()
        first = self.service.erase_owner(self.owner, request_id=self.request_id)
        replay = self.service.erase_owner(self.owner, request_id=self.request_id)
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["evidence_ref"], first["evidence_ref"])
        with self.assertRaisesRegex(KnowledgeErasureError, "matching_owner_work_fence_required"):
            self.service.erase_owner(self.owner, request_id="different-request")

    def test_pseudonymized_scope_still_blocks_if_owner_tombstone_table_is_lost(self):
        self._fence()
        self.service.erase_owner(self.owner, request_id=self.request_id)
        self.db.execute("DROP TABLE yuki_knowledge_owner_erasure")
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeErasureError, "owner_knowledge_erased"):
            assert_owner_not_erased(self.db, self.owner)

    def test_database_failure_rolls_back_tombstones_and_all_deletions(self):
        self._fence()
        self.db.execute("""
            CREATE TRIGGER deny_knowledge_source_delete
            BEFORE DELETE ON knowledge_sources
            BEGIN SELECT RAISE(ABORT,'injected_delete_failure'); END
        """)
        self.db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.service.erase_owner(self.owner, request_id=self.request_id)
        self.assertEqual(self.db.execute(
            "SELECT status FROM knowledge_sources WHERE source_id='source-a'"
        ).fetchone()[0], "active")
        self.assertIsNotNone(self.db.execute(
            "SELECT 1 FROM knowledge_chunks WHERE source_id='source-a'"
        ).fetchone())
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM yuki_knowledge_owner_erasure"
        ).fetchone())
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_tombstone_blocks_knowledge_management_and_generation_authorization(self):
        self._fence()
        self.service.erase_owner(self.owner, request_id=self.request_id)
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: SimpleNamespace(
                user_id="owner-b" if token.startswith("peer") else self.owner
            ),
        )
        # A stale importer may recreate a scope row; management must still
        # consult the durable owner tombstone before restoring workspace access.
        now = "2026-12-16T00:00:00Z"
        self.db.execute(
            "INSERT INTO knowledge_scopes VALUES (?,?,?,?,?,?,?)",
            ("scope-new", self.owner, "workspace-new", "policy-v1", "active", now, now),
        )
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeAuthorizationManagementError, "owner_knowledge_erased"):
            manager.bootstrap_workspace_owner(
                session_token="owner-session", workspace_id="workspace-new",
                scope_id="scope-new",
            )
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM knowledge_workspace_memberships WHERE workspace_id='workspace-new'"
        ).fetchone())
        # A different workspace owner cannot restore the erased principal as a
        # member or grant recipient after the account tombstone is committed.
        with self.assertRaises(KnowledgeErasureError):
            manager.set_membership(
                session_token="peer-owner-session", workspace_id="workspace-b",
                user_id=self.owner, role="member",
            )
        with self.assertRaises(KnowledgeErasureError):
            manager.set_source_grant(
                session_token="peer-owner-session", workspace_id="workspace-b",
                user_id=self.owner, source_id="source-b", action="knowledge:read",
            )

        # Simulate a stale importer attempting to reintroduce an owner scope/source.
        self._insert_owner_source(self.owner, "scope-recreated", "workspace-recreated", "source-recreated")
        self.db.commit()
        repository = KnowledgeGenerationRepository(
            self.db,
            authorize=lambda token, workspace, source, action, revision: SimpleNamespace(
                actor_id=self.owner, workspace_id=workspace, resource_id=source,
                action=action, policy_revision=revision,
            ),
            verify_source=lambda *args, **kwargs: True,
            verify_parsed_chunks=lambda *args, **kwargs: True,
        )
        with self.assertRaisesRegex(KnowledgeErasureError, "owner_knowledge_erased"):
            repository._authorization(
                "stale-session", "workspace-recreated", "source-recreated", "knowledge:ingest",
            )
        retrieval = KnowledgeRetrievalRepository(
            self.db,
            authorize=lambda token, workspace, source, action, revision: SimpleNamespace(
                actor_id=self.owner, workspace_id=workspace, resource_id=source,
                action=action, policy_revision=revision,
            ),
        )
        self.assertIsNone(retrieval._authorize_candidate(
            "stale-session", "workspace-recreated", "source-recreated",
        ))
        authorization = KnowledgeAuthorizationRepository(self.db)
        self.assertFalse(authorization.is_authorized(
            self.owner, "workspace-recreated", "source-recreated",
            "knowledge:ingest", "policy-v1",
        ))


class KnowledgeErasureCoordinatorTests(unittest.TestCase):
    def test_coordinator_completes_only_knowledge_stage_with_verified_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"), password_iterations=100_000,
                session_ttl_seconds=3600, max_failed_logins=3, lockout_seconds=30,
            )
            owner = auth.create_account("knowledge.owner", "A sufficiently long password 8!")
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            request = ledger.create_request(
                owner_id=owner.user_id, idempotency_key="knowledge-erasure",
                actor_id=owner.user_id, policy_version="privacy-v1",
            )
            conversations = ConversationStore(str(root / "conversations.sqlite3"))
            conversations.fence_owner_work(
                owner_id=owner.user_id, request_id=request["request_id"],
            )
            for stage_name in ERASURE_STAGES[:5]:
                claim = ledger.claim_stage(
                    owner_id=owner.user_id, request_id=request["request_id"],
                    stage_name=stage_name, worker_id="trusted-erasure-worker",
                )
                ledger.complete_stage(
                    owner_id=owner.user_id, request_id=request["request_id"],
                    stage_name=stage_name, worker_id="trusted-erasure-worker",
                    lease_token=claim["lease_token"], adapter_version="test-prior-stage-v1",
                    evidence_ref="test-prior-stage:" + stage_name,
                )
            db = sqlite3.connect(":memory:")
            db.execute("PRAGMA foreign_keys=ON")
            initialize_knowledge_schema(db)
            service = KnowledgeCoreErasureService(db, work_fence_store=conversations)
            service._db.commit()
            coordinator = AccountErasureCoordinator(
                ledger, auth, worker_id="trusted-erasure-worker",
                conversation_store=conversations, knowledge_service=service,
            )
            result = coordinator.run_knowledge_stage(
                owner_id=owner.user_id, request_id=request["request_id"],
            )
            self.assertEqual(result["status"], "completed")
            self.assertTrue(result["evidence_ref"].startswith("owner-knowledge-erasure:"))
            replay = coordinator.run_knowledge_stage(
                owner_id=owner.user_id, request_id=request["request_id"],
            )
            self.assertTrue(replay["idempotent_replay"])
            self.assertEqual(replay["evidence_ref"], result["evidence_ref"])
            self.assertEqual(ledger.get_request(
                owner_id=owner.user_id, request_id=request["request_id"],
            )["stages"][5]["status"], "completed")
            db.close()


if __name__ == "__main__":
    unittest.main()
