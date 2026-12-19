import hashlib
import json
import sqlite3
import unittest
from types import SimpleNamespace

from knowledge.sqlite_generation_repository import (
    KnowledgeGenerationError, KnowledgeGenerationRepository,
    canonical_posix_file_identity,
)
from knowledge.sqlite_repository import initialize_knowledge_schema
from automation.knowledge_search_tool_adapter import build_knowledge_search_protocol
from core.tool_execution_context import ToolExecutionContext


class KnowledgeGenerationRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        initialize_knowledge_schema(self.db)
        self.db.execute(
            "INSERT INTO knowledge_scopes VALUES (?,?,?,?,?,?,?)",
            ("scope-a", "owner-a", "workspace-a", "policy-1", "active", "now", "now"),
        )
        self.db.execute(
            "INSERT INTO knowledge_sources VALUES (?,?,?,?,?,?,?,?,?)",
            ("source-a", "scope-a", "owner-a", "workspace-a", "docs/a.md",
             "legacy-file-identity", "pending", "now", "now"),
        )
        self.db.execute(
            "INSERT INTO knowledge_workspace_memberships VALUES (?,?,?,?,?,?)",
            ("workspace-a", "user-a", "member", "active", "now", "now"),
        )
        self.db.execute(
            "INSERT INTO knowledge_source_grants VALUES (?,?,?,?,?,?,?,?,?)",
            ("grant-a", "source-a", "scope-a", "workspace-a", "user-a",
             "knowledge:ingest", "active", "now", "now"),
        )
        self.db.execute(
            "INSERT INTO knowledge_source_grants VALUES (?,?,?,?,?,?,?,?,?)",
            ("grant-read", "source-a", "scope-a", "workspace-a", "user-a",
             "knowledge:read", "active", "now", "now"),
        )
        self.db.commit()
        self.authorizations = []
        self.verifications = []
        self.session_revoked = False
        def authorize(token, workspace, source, action, revision):
            self.authorizations.append((token, workspace, source, action, revision))
            if token != "live-session" or self.session_revoked:
                return None
            return SimpleNamespace(
                actor_id="user-a", workspace_id=workspace, resource_id=source,
                action=action, policy_revision=revision,
            )
        def verify(token, workspace, source, path, identity, digest, *, action):
            self.verifications.append((token, workspace, source, path, identity, digest, action))
            return (token == "live-session" and identity == self.identity
                    and digest == hashlib.sha256(self.source_bytes).hexdigest())
        self.source_bytes = b"alpha beta gamma"
        self.identity = canonical_posix_file_identity(SimpleNamespace(
            device=1, inode=2, link_count=1, size=len(self.source_bytes),
            mtime_ns=3, ctime_ns=4,
        ))
        def verify_parsed(source_bytes, parser_id, parser_version, chunks):
            if (parser_id, parser_version) != ("plain", "1"):
                return False
            return all(
                chunk["text"].encode("utf-8") == source_bytes[chunk["byte_start"]:chunk["byte_end"]]
                for chunk in chunks
            )
        self.repo = KnowledgeGenerationRepository(
            self.db, authorize=authorize, verify_source=verify,
            verify_parsed_chunks=verify_parsed,
        )

    def tearDown(self):
        self.db.close()

    def stage(self, token="live-session", data=None, created_at="2026-12-02T12:00:00Z"):
        data = self.source_bytes if data is None else data
        return self.repo.stage_generation(
            session_token=token, workspace_id="workspace-a", source_id="source-a",
            relative_path="docs/a.md", source_file_identity=self.identity,
            source_bytes=data, parser_id="plain", parser_version="1",
            chunker_id="fixed", chunker_version="1",
            chunks=[{"text": data.decode("utf-8"), "byte_start": 0, "byte_end": len(data)}],
            created_at=created_at,
        )

    def test_stage_rejects_timestamps_without_timezone_or_valid_iso_format(self):
        for value in ("not-a-time", "2026-12-02T12:00:00"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(KnowledgeGenerationError, "invalid_created_at"):
                    self.stage(created_at=value)

    def test_activation_rejects_timestamps_without_timezone_or_valid_iso_format(self):
        candidate = self.stage()
        for value in ("not-a-time", "2026-12-02T12:01:00"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(KnowledgeGenerationError, "invalid_activated_at"):
                    self.repo.activate_generation(
                        session_token="live-session", workspace_id="workspace-a",
                        source_id="source-a", generation_id=candidate.generation_id,
                        activated_at=value,
                    )

    def test_stage_is_invisible_until_atomic_activation(self):
        candidate = self.stage()
        self.assertEqual(
            self.db.execute("SELECT state FROM knowledge_generations WHERE generation_id=?",
                            (candidate.generation_id,)).fetchone()[0],
            "staging",
        )
        self.assertEqual(
            self.db.execute("SELECT status FROM knowledge_sources WHERE source_id='source-a'").fetchone()[0],
            "pending",
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM knowledge_source_activation").fetchone()[0], 0,
        )
        self.assertEqual(self.repo.verify_staged_generation(candidate.generation_id), candidate)
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a",
            source_id="source-a", generation_id=candidate.generation_id,
            activated_at="2026-12-02T12:01:00Z",
        )
        self.assertEqual(
            self.db.execute("SELECT state FROM knowledge_generations WHERE generation_id=?",
                            (candidate.generation_id,)).fetchone()[0],
            "active",
        )
        self.assertEqual(
            self.db.execute("SELECT status FROM knowledge_sources WHERE source_id='source-a'").fetchone()[0],
            "active",
        )
        self.assertEqual(
            self.db.execute("SELECT generation_id FROM knowledge_source_activation").fetchone()[0],
            candidate.generation_id,
        )
        self.assertEqual(
            self.db.execute("SELECT file_identity FROM knowledge_sources").fetchone()[0],
            self.identity,
        )
        self.assertTrue(self.verifications)
        self.assertEqual(self.verifications[-1][-1], "knowledge:ingest")

    def test_search_returns_only_activated_generation(self):
        candidate = self.stage()
        self.assertEqual(self.repo.search_published(
            session_token="live-session", workspace_id="workspace-a", query="alpha beta"), [])
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        results = self.repo.search_published(
            session_token="live-session", workspace_id="workspace-a", query="alpha beta")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["text"], self.source_bytes.decode("utf-8"))
        self.assertEqual(results[0]["generation_id"], candidate.generation_id)
        self.assertEqual(results[0]["generation_created_at"], "2026-12-02T12:00:00+00:00")
        self.assertEqual(results[0]["generation_activated_at"], "2026-12-02T12:01:00+00:00")
        self.assertEqual(results[0]["citation_format"], "yuki-knowledge-citation-v1")
        self.assertRegex(results[0]["citation_id"], r"^[0-9a-f]{64}$")
        citation_material = {
            "format": "yuki-knowledge-citation-v1",
            "source_id": results[0]["source_id"],
            "generation_id": results[0]["generation_id"],
            "content_sha256": results[0]["content_sha256"],
            "chunk_id": results[0]["chunk_id"],
            "chunk_sha256": results[0]["chunk_sha256"],
            "byte_start": results[0]["byte_start"],
            "byte_end": results[0]["byte_end"],
        }
        expected_citation_id = hashlib.sha256(
            json.dumps(
                citation_material, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()
        self.assertEqual(results[0]["citation_id"], expected_citation_id)
        repeated = self.repo.search_published(
            session_token="live-session", workspace_id="workspace-a", query="alpha beta"
        )
        self.assertEqual(repeated[0]["citation_id"], results[0]["citation_id"])
        self.assertEqual(results[0]["content_sha256"], hashlib.sha256(self.source_bytes).hexdigest())
        self.assertEqual(results[0]["scope_id"], "scope-a")
        self.assertTrue(results[0]["chunk_id"])
        self.assertEqual(results[0]["chunk_sha256"], hashlib.sha256(self.source_bytes).hexdigest())
        self.assertEqual(results[0]["chunk_ordinal"], 0)
        self.assertEqual(results[0]["byte_start"], 0)
        self.assertEqual(results[0]["byte_end"], len(self.source_bytes))
        self.assertEqual(results[0]["parser_id"], "plain")
        self.assertEqual(results[0]["parser_version"], "1")
        self.assertEqual(results[0]["chunker_id"], "fixed")
        self.assertEqual(results[0]["chunker_version"], "1")
        self.assertEqual(self.verifications[-1][-1], "knowledge:read")
        self.assertEqual(self.db.execute(
            "SELECT outcome FROM knowledge_authorization_audit WHERE action='knowledge:read'"
        ).fetchone()[0], "allowed")

    def test_read_only_grant_can_retrieve_without_ingest_grant(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        self.db.execute(
            "UPDATE knowledge_source_grants SET status='revoked' WHERE action='knowledge:ingest'"
        )
        self.db.commit()
        results = self.repo.search_published(
            session_token="live-session", workspace_id="workspace-a", query="alpha"
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(self.verifications[-1][-1], "knowledge:read")
        self.assertEqual(
            self.db.execute(
                "SELECT outcome FROM knowledge_authorization_audit WHERE action='knowledge:read'"
            ).fetchone()[0],
            "allowed",
        )

    def test_search_refuses_source_that_changed_after_publication(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        self.source_bytes = b"changed after publication"
        with self.assertRaisesRegex(KnowledgeGenerationError, "published_source_changed"):
            self.repo.search_published(
                session_token="live-session", workspace_id="workspace-a", query="alpha")

    def test_search_rechecks_live_session_after_secure_source_read(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        original_verify = self.repo._verify_source
        def revoke_during_read(*args, **kwargs):
            verified = original_verify(*args, **kwargs)
            self.session_revoked = True
            return verified
        self.repo._verify_source = revoke_during_read
        with self.assertRaisesRegex(KnowledgeGenerationError, "fresh_authorization_denied"):
            self.repo.search_published(
                session_token="live-session", workspace_id="workspace-a", query="alpha")
        audit = self.db.execute(
            "SELECT outcome,actor_id FROM knowledge_authorization_audit WHERE action='knowledge:read'"
        ).fetchone()
        self.assertEqual(audit["outcome"], "denied")
        self.assertEqual(audit["actor_id"], "user-a")

    def test_search_fails_closed_when_policy_revision_changes_during_source_read(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        original_verify = self.repo._verify_source
        original_authorize = self.repo._authorize

        def change_policy_during_read(*args, **kwargs):
            verified = original_verify(*args, **kwargs)
            self.repo._authorize = lambda token, workspace, source, action, revision: (
                SimpleNamespace(
                    actor_id="user-a", workspace_id=workspace, resource_id=source,
                    action=action, policy_revision="policy-2",
                )
            )
            return verified

        self.repo._verify_source = change_policy_during_read
        with self.assertRaisesRegex(
            KnowledgeGenerationError, "authorization_policy_revision_mismatch"
        ):
            self.repo.search_published(
                session_token="live-session", workspace_id="workspace-a", query="alpha"
            )
        self.repo._authorize = original_authorize
        self.assertEqual(
            self.db.execute(
                "SELECT outcome FROM knowledge_authorization_audit WHERE action='knowledge:read'"
            ).fetchone()[0],
            "denied",
        )

    def test_search_fails_closed_when_authenticated_actor_changes_during_source_read(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        original_verify = self.repo._verify_source

        def change_actor_during_read(*args, **kwargs):
            verified = original_verify(*args, **kwargs)
            self.repo._authorize = lambda token, workspace, source, action, revision: (
                SimpleNamespace(
                    actor_id="user-b", workspace_id=workspace, resource_id=source,
                    action=action, policy_revision=revision,
                )
            )
            return verified

        self.repo._verify_source = change_actor_during_read
        with self.assertRaisesRegex(
            KnowledgeGenerationError, "authorization_context_changed_during_source_read"
        ):
            self.repo.search_published(
                session_token="live-session", workspace_id="workspace-a", query="alpha"
            )
        self.assertEqual(
            self.db.execute(
                "SELECT outcome FROM knowledge_authorization_audit WHERE action='knowledge:read'"
            ).fetchone()[0],
            "denied",
        )

    def test_search_denies_revoked_read_grant_before_returning_text(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        self.db.execute("UPDATE knowledge_source_grants SET status='revoked' WHERE action='knowledge:read'")
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeGenerationError, "local_read_grant_denied"):
            self.repo.search_published(
                session_token="live-session", workspace_id="workspace-a", query="alpha")
        self.assertEqual(self.db.execute(
            "SELECT outcome FROM knowledge_authorization_audit WHERE action='knowledge:read'"
        ).fetchone()[0], "denied")

    def test_search_denies_revoked_membership_before_returning_text(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        self.db.execute("UPDATE knowledge_workspace_memberships SET status='revoked'")
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeGenerationError, "local_read_grant_denied"):
            self.repo.search_published(
                session_token="live-session", workspace_id="workspace-a", query="alpha")

    def test_search_fails_closed_when_retrieval_audit_cannot_be_written(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        self.db.execute("DROP TABLE knowledge_authorization_audit")
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeGenerationError, "retrieval_audit_failed"):
            self.repo.search_published(
                session_token="live-session", workspace_id="workspace-a", query="alpha")

    def test_search_is_bounded_and_rejects_invalid_limits(self):
        with self.assertRaisesRegex(KnowledgeGenerationError, "invalid_search_limit"):
            self.repo.search_published(
                session_token="live-session", workspace_id="workspace-a", query="alpha", limit=21)

    def test_repository_refuses_ambient_transaction_without_rolling_it_back(self):
        self.db.execute("BEGIN")
        self.db.execute("UPDATE knowledge_sources SET updated_at='caller-owned'")
        with self.assertRaisesRegex(KnowledgeGenerationError, "requires_idle_connection"):
            self.stage()
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(
            self.db.execute("SELECT updated_at FROM knowledge_sources").fetchone()[0],
            "caller-owned",
        )
        self.db.rollback()

    def test_stage_rejects_actor_change_during_parser_verification(self):
        original_verifier = self.repo._verify_parsed_chunks
        def change_actor(source_bytes, parser_id, parser_version, chunks):
            verified = original_verifier(source_bytes, parser_id, parser_version, chunks)
            self.repo._authorize = lambda token, workspace, source, action, revision: (
                SimpleNamespace(
                    actor_id="user-b", workspace_id=workspace, resource_id=source,
                    action=action, policy_revision=revision,
                )
            )
            return verified
        self.repo._verify_parsed_chunks = change_actor
        with self.assertRaisesRegex(
            KnowledgeGenerationError, "authorization_context_changed_during_parsing"
        ):
            self.stage()
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM knowledge_generations").fetchone()[0], 0
        )

    def test_activate_rejects_actor_change_during_source_verification(self):
        candidate = self.stage()
        original_verify = self.repo._verify_source
        def change_actor(*args, **kwargs):
            verified = original_verify(*args, **kwargs)
            self.repo._authorize = lambda token, workspace, source, action, revision: (
                SimpleNamespace(
                    actor_id="user-b", workspace_id=workspace, resource_id=source,
                    action=action, policy_revision=revision,
                )
            )
            return verified
        self.repo._verify_source = change_actor
        with self.assertRaisesRegex(
            KnowledgeGenerationError, "authorization_context_changed_during_source_verification"
        ):
            self.repo.activate_generation(
                session_token="live-session", workspace_id="workspace-a",
                source_id="source-a", generation_id=candidate.generation_id,
                activated_at="2026-12-02T12:01:00Z",
            )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM knowledge_source_activation").fetchone()[0], 0
        )
        self.assertEqual(
            self.db.execute(
                "SELECT state FROM knowledge_generations WHERE generation_id=?",
                (candidate.generation_id,),
            ).fetchone()[0],
            "staging",
        )

    def test_chunks_must_be_verified_as_output_of_trusted_parser(self):
        with self.assertRaisesRegex(KnowledgeGenerationError, "parsed_chunks_not_bound_to_source"):
            self.repo.stage_generation(
                session_token="live-session", workspace_id="workspace-a", source_id="source-a",
                relative_path="docs/a.md", source_file_identity=self.identity,
                source_bytes=self.source_bytes, parser_id="plain", parser_version="1",
                chunker_id="fixed", chunker_version="1",
                chunks=[{"text":"attacker supplied text", "byte_start":0, "byte_end":len(self.source_bytes)}],
                created_at="2026-12-02T12:00:00Z",
            )
        self.assertEqual(self.db.execute("SELECT count(*) FROM knowledge_generations").fetchone()[0], 0)

    def test_expired_session_cannot_stage(self):
        with self.assertRaises(KnowledgeGenerationError):
            self.stage(token="expired")
        self.assertEqual(self.db.execute("SELECT count(*) FROM knowledge_generations").fetchone()[0], 0)

    def test_revoked_local_ingest_grant_cannot_activate_candidate(self):
        candidate = self.stage()
        self.db.execute("UPDATE knowledge_source_grants SET status='revoked'")
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeGenerationError, "local_ingest_grant_revoked"):
            self.repo.activate_generation(
                session_token="live-session", workspace_id="workspace-a",
                source_id="source-a", generation_id=candidate.generation_id,
                activated_at="2026-12-02T12:01:00Z",
            )
        self.assertEqual(
            self.db.execute("SELECT state FROM knowledge_generations WHERE generation_id=?",
                            (candidate.generation_id,)).fetchone()[0],
            "staging",
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM knowledge_source_activation").fetchone()[0], 0)

    def test_source_digest_mismatch_prevents_activation(self):
        candidate = self.stage()
        self.source_bytes = b"different source"
        with self.assertRaisesRegex(KnowledgeGenerationError, "source_identity_or_digest_changed"):
            self.repo.activate_generation(
                session_token="live-session", workspace_id="workspace-a",
                source_id="source-a", generation_id=candidate.generation_id,
                activated_at="2026-12-02T12:01:00Z",
            )
        self.assertEqual(
            self.db.execute("SELECT state FROM knowledge_generations WHERE generation_id=?",
                            (candidate.generation_id,)).fetchone()[0],
            "staging",
        )

    def test_failed_second_generation_keeps_previous_active_generation(self):
        first = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=first.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        second = self.stage()
        self.db.execute(
            "CREATE TRIGGER fail_activation BEFORE INSERT ON knowledge_source_activation "
            "WHEN NEW.generation_id != '" + first.generation_id + "' "
            "BEGIN SELECT RAISE(ABORT,'injected failure'); END"
        )
        self.db.commit()
        with self.assertRaises(KnowledgeGenerationError):
            self.repo.activate_generation(
                session_token="live-session", workspace_id="workspace-a", source_id="source-a",
                generation_id=second.generation_id, activated_at="2026-12-02T12:02:00Z",
            )
        self.assertEqual(
            self.db.execute("SELECT generation_id FROM knowledge_source_activation").fetchone()[0],
            first.generation_id,
        )
        self.assertEqual(
            self.db.execute("SELECT state FROM knowledge_generations WHERE generation_id=?",
                            (first.generation_id,)).fetchone()[0],
            "active",
        )
        self.assertEqual(
            self.db.execute("SELECT state FROM knowledge_generations WHERE generation_id=?",
                            (second.generation_id,)).fetchone()[0],
            "staging",
        )
        self.assertEqual(
            self.db.execute("SELECT status FROM knowledge_sources").fetchone()[0], "active",
        )


    def test_file_identity_change_prevents_activation(self):
        candidate = self.stage()
        self.identity = canonical_posix_file_identity(SimpleNamespace(
            device=1, inode=99, link_count=1, size=len(self.source_bytes),
            mtime_ns=5, ctime_ns=6,
        ))
        with self.assertRaisesRegex(KnowledgeGenerationError, "source_identity_or_digest_changed"):
            self.repo.activate_generation(
                session_token="live-session", workspace_id="workspace-a",
                source_id="source-a", generation_id=candidate.generation_id,
                activated_at="2026-12-02T12:01:00Z",
            )
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM knowledge_source_activation"
        ).fetchone()[0], 0)

    def test_stale_candidate_cannot_replace_a_newer_activation(self):
        first = self.stage()
        second = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=first.generation_id, activated_at="2026-12-02T12:01:00Z",
        )
        with self.assertRaisesRegex(KnowledgeGenerationError, "source_identity_or_policy_predecessor_changed"):
            self.repo.activate_generation(
                session_token="live-session", workspace_id="workspace-a", source_id="source-a",
                generation_id=second.generation_id, activated_at="2026-12-02T12:02:00Z",
            )
        self.assertEqual(
            self.db.execute("SELECT generation_id FROM knowledge_source_activation").fetchone()[0],
            first.generation_id,
        )

    def test_term_index_tampering_is_detected(self):
        candidate = self.stage()
        self.db.execute(
            "UPDATE knowledge_terms SET frequency=frequency+1 WHERE generation_id=?",
            (candidate.generation_id,),
        )
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeGenerationError, "staged_term_index_integrity_mismatch"):
            self.repo.verify_staged_generation(candidate.generation_id)

    def test_manifest_tampering_is_detected(self):
        candidate = self.stage()
        self.db.execute(
            "UPDATE knowledge_chunks SET text='tampered' WHERE generation_id=?",
            (candidate.generation_id,),
        )
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeGenerationError, "staged_chunk_integrity_mismatch"):
            self.repo.verify_staged_generation(candidate.generation_id)

    def test_reclaim_only_unpublished_terminal_generation(self):
        candidate = self.stage()
        with self.assertRaisesRegex(KnowledgeGenerationError, "not_reclaimable"):
            self.repo.reclaim_generation(candidate.generation_id)
        self.repo.abort_generation(
            session_token="live-session", workspace_id="workspace-a",
            source_id="source-a", generation_id=candidate.generation_id,
        )
        self.assertTrue(self.repo.reclaim_generation(candidate.generation_id))
        self.assertIsNone(self.db.execute(
            "SELECT 1 FROM knowledge_generations WHERE generation_id=?",
            (candidate.generation_id,),
        ).fetchone())

    def test_source_identity_size_must_match_exact_source_bytes(self):
        mismatched = canonical_posix_file_identity(SimpleNamespace(
            device=1, inode=2, link_count=1, size=len(self.source_bytes) + 1,
            mtime_ns=3, ctime_ns=4,
        ))
        with self.assertRaisesRegex(KnowledgeGenerationError, "source_identity_size_mismatch"):
            self.repo.stage_generation(
                session_token="live-session", workspace_id="workspace-a", source_id="source-a",
                relative_path="docs/a.md", source_file_identity=mismatched,
                source_bytes=self.source_bytes, parser_id="plain", parser_version="1",
                chunker_id="fixed", chunker_version="1",
                chunks=[{"text":"alpha", "byte_start":0, "byte_end":5}],
                created_at="now",
            )

    def test_bounds_reject_empty_or_out_of_range_chunks(self):
        with self.assertRaises(KnowledgeGenerationError):
            self.repo.stage_generation(
                session_token="live-session", workspace_id="workspace-a", source_id="source-a",
                relative_path="docs/a.md", source_file_identity=self.identity,
                source_bytes=self.source_bytes, parser_id="plain", parser_version="1",
                chunker_id="fixed", chunker_version="1",
                chunks=[{"text":"bad", "byte_start":0, "byte_end":999}],
                created_at="now",
            )


    def test_authenticated_guarded_protocol_retrieves_from_real_generation_repository(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )

        class AuthService:
            def resolve_session(inner_self, token):
                if token != "live-session" or self.session_revoked:
                    return None
                return SimpleNamespace(user_id="user-a", authorization_version=1)

        class Policy:
            def authorize_tool(inner_self, name):
                return name == "knowledge.search"

        protocol, schema = build_knowledge_search_protocol(
            {},
            Policy(),
            AuthService(),
            self.repo,
            workspace_resolver=lambda principal: "workspace-a" if principal.user_id == "user-a" else None,
            context_required_tools=set(),
            legacy_tools=set(),
        )
        self.assertEqual(schema["function"]["name"], "knowledge.search")
        results = protocol.dispatch(
            '{"tool_calls":[{"id":"search-1","name":"knowledge.search","arguments":{"query":"alpha beta"}}]}',
            execution_context=ToolExecutionContext(
                actor_id="user-a", session_token="live-session", request_id="req-knowledge-e2e"
            ),
        )
        decoded = __import__("json").loads(results[0].output)
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0]["text"], self.source_bytes.decode("utf-8"))
        self.assertEqual(decoded[0]["generation_id"], candidate.generation_id)
        self.assertEqual(self.verifications[-1][-1], "knowledge:read")
        self.assertEqual(
            self.db.execute(
                "SELECT outcome FROM knowledge_authorization_audit WHERE action='knowledge:read'"
            ).fetchone()[0],
            "allowed",
        )

    def test_authenticated_guarded_protocol_denies_after_live_session_revocation(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )

        class AuthService:
            def resolve_session(inner_self, token):
                if token != "live-session" or self.session_revoked:
                    return None
                return SimpleNamespace(user_id="user-a", authorization_version=1)

        class Policy:
            def authorize_tool(inner_self, name):
                return name == "knowledge.search"

        protocol, _ = build_knowledge_search_protocol(
            {}, Policy(), AuthService(), self.repo,
            workspace_resolver=lambda principal: "workspace-a",
            context_required_tools=set(), legacy_tools=set(),
        )
        self.session_revoked = True
        results = protocol.dispatch(
            '{"tool_calls":[{"id":"search-2","name":"knowledge.search","arguments":{"query":"alpha"}}]}',
            execution_context=ToolExecutionContext(
                actor_id="user-a", session_token="live-session", request_id="req-revoked"
            ),
        )
        self.assertEqual(results[0].output, "Knowledge search denied.")


    def test_authenticated_guarded_protocol_denies_revoked_workspace_membership(self):
        candidate = self.stage()
        self.repo.activate_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            generation_id=candidate.generation_id, activated_at="2026-12-02T12:01:00Z",
        )

        class AuthService:
            def resolve_session(inner_self, token):
                if token != "live-session":
                    return None
                return SimpleNamespace(user_id="user-a", authorization_version=1)

        class Policy:
            def authorize_tool(inner_self, name):
                return name == "knowledge.search"

        protocol, _ = build_knowledge_search_protocol(
            {}, Policy(), AuthService(), self.repo,
            workspace_resolver=lambda principal: "workspace-a",
            context_required_tools=set(), legacy_tools=set(),
        )
        self.db.execute(
            "UPDATE knowledge_workspace_memberships SET status='revoked' "
            "WHERE workspace_id='workspace-a' AND user_id='user-a'"
        )
        self.db.commit()
        results = protocol.dispatch(
            '{"tool_calls":[{"id":"search-3","name":"knowledge.search","arguments":{"query":"alpha"}}]}',
            execution_context=ToolExecutionContext(
                actor_id="user-a", session_token="live-session", request_id="req-membership-revoked"
            ),
        )
        self.assertEqual(results[0].output, "Knowledge search denied.")
        self.assertEqual(
            self.db.execute(
                "SELECT outcome FROM knowledge_authorization_audit "
                "WHERE action='knowledge:read' ORDER BY occurred_at DESC LIMIT 1"
            ).fetchone()[0],
            "denied",
        )


if __name__ == "__main__":
    unittest.main()
