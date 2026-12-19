import hashlib
import sqlite3
import unittest
from types import SimpleNamespace

from knowledge.sqlite_generation_repository import (
    KnowledgeGenerationRepository, canonical_posix_file_identity,
)
from knowledge.sqlite_retrieval_repository import (
    KnowledgeRetrievalError, KnowledgeRetrievalRepository,
)
from knowledge.sqlite_repository import initialize_knowledge_schema


class KnowledgeRetrievalRepositoryTests(unittest.TestCase):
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
        for action in ("knowledge:ingest", "knowledge:read"):
            self.db.execute(
                "INSERT INTO knowledge_source_grants VALUES (?,?,?,?,?,?,?,?,?)",
                (f"grant-{action}", "source-a", "scope-a", "workspace-a", "user-a",
                 action, "active", "now", "now"),
            )
        self.db.commit()
        self.source_bytes = b"alpha beta gamma"
        self.identity = canonical_posix_file_identity(SimpleNamespace(
            device=1, inode=2, link_count=1, size=len(self.source_bytes),
            mtime_ns=3, ctime_ns=4,
        ))
        def authorize(token, workspace, source, action, revision):
            if token != "live-session":
                return None
            return SimpleNamespace(
                actor_id="user-a", workspace_id=workspace, resource_id=source,
                action=action, policy_revision=revision,
            )
        def verify(token, workspace, source, path, identity, digest, *, action):
            return (token == "live-session" and action in {"knowledge:ingest", "knowledge:search"}
                    and identity == self.identity
                    and digest == hashlib.sha256(self.source_bytes).hexdigest())
        def verify_parsed_chunks(source_bytes, parser_id, parser_version, chunks):
            if parser_id != "plain" or parser_version != "1":
                return False
            try:
                for chunk in chunks:
                    start, end = chunk["byte_start"], chunk["byte_end"]
                    if (type(start) is not int or type(end) is not int
                            or start < 0 or end <= start or end > len(source_bytes)
                            or source_bytes[start:end].decode("utf-8") != chunk["text"]):
                        return False
            except (KeyError, TypeError, UnicodeDecodeError):
                return False
            return True

        self.generation_repo = KnowledgeGenerationRepository(
            self.db, authorize=authorize, verify_source=verify,
            verify_parsed_chunks=verify_parsed_chunks,
        )
        self.authorize_calls = []
        def read_authorize(token, workspace, source, action, revision):
            self.authorize_calls.append((token, workspace, source, action, revision))
            if token != "live-session":
                return None
            return SimpleNamespace(
                actor_id="user-a", workspace_id=workspace, resource_id=source,
                action=action, policy_revision=revision,
            )
        self.read_authorize = read_authorize
        self.repo = KnowledgeRetrievalRepository(self.db, authorize=read_authorize)

    def tearDown(self):
        self.db.close()

    def stage(self, *, activate=True):
        candidate = self.generation_repo.stage_generation(
            session_token="live-session", workspace_id="workspace-a", source_id="source-a",
            relative_path="docs/a.md", source_file_identity=self.identity,
            source_bytes=self.source_bytes, parser_id="plain", parser_version="1",
            chunker_id="fixed", chunker_version="1",
            chunks=[
                {"text":"alpha beta", "byte_start":0, "byte_end":10},
                {"text":"beta gamma", "byte_start":6, "byte_end":16},
            ],
            created_at="2026-12-02T12:00:00Z",
        )
        if activate:
            self.generation_repo.activate_generation(
                session_token="live-session", workspace_id="workspace-a",
                source_id="source-a", generation_id=candidate.generation_id,
                activated_at="2026-12-02T12:01:00Z",
            )
        return candidate

    def test_returns_only_published_active_generation_chunks(self):
        candidate = self.stage()
        results = self.repo.search(
            session_token="live-session", workspace_id="workspace-a",
            query="alpha", limit=5,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].generation_id, candidate.generation_id)
        self.assertEqual(results[0].text, "alpha beta")
        self.assertEqual(results[0].source_id, "source-a")
        self.assertEqual(self.authorize_calls, [
            ("live-session", "workspace-a", "source-a", "knowledge:read", "policy-1")
        ])

    def test_staging_generation_is_never_searchable(self):
        self.stage(activate=False)
        self.assertEqual(self.repo.search(
            session_token="live-session", workspace_id="workspace-a",
            query="alpha",
        ), [])
        self.assertEqual(self.authorize_calls, [])

    def test_revoked_grant_between_ranking_and_text_read_denies_candidate(self):
        self.stage()
        def revoke_during_live_auth(token, workspace, source, action, revision):
            self.db.execute(
                "UPDATE knowledge_source_grants SET status='revoked' "
                "WHERE source_id=? AND action='knowledge:read'", (source,)
            )
            self.db.commit()
            return SimpleNamespace(
                actor_id="user-a", workspace_id=workspace, resource_id=source,
                action=action, policy_revision=revision,
            )
        self.repo = KnowledgeRetrievalRepository(self.db, authorize=revoke_during_live_auth)
        self.assertEqual(self.repo.search(
            session_token="live-session", workspace_id="workspace-a", query="alpha"
        ), [])

    def test_source_deactivation_between_ranking_and_text_read_denies_candidate(self):
        self.stage()
        def deactivate_during_live_auth(token, workspace, source, action, revision):
            self.db.execute("UPDATE knowledge_sources SET status='stale' WHERE source_id=?", (source,))
            self.db.execute("DELETE FROM knowledge_source_activation WHERE source_id=?", (source,))
            self.db.commit()
            return SimpleNamespace(
                actor_id="user-a", workspace_id=workspace, resource_id=source,
                action=action, policy_revision=revision,
            )
        self.repo = KnowledgeRetrievalRepository(self.db, authorize=deactivate_during_live_auth)
        self.assertEqual(self.repo.search(
            session_token="live-session", workspace_id="workspace-a", query="alpha"
        ), [])

    def test_expired_session_returns_no_content(self):
        self.stage()
        self.assertEqual(self.repo.search(
            session_token="expired", workspace_id="workspace-a", query="alpha"
        ), [])

    def test_reauthorizes_each_candidate_chunk(self):
        self.stage()
        results = self.repo.search(
            session_token="live-session", workspace_id="workspace-a",
            query="beta", limit=2,
        )
        self.assertEqual(len(results), 2)
        self.assertEqual(len(self.authorize_calls), 2)
        self.assertTrue(all(call[3] == "knowledge:read" for call in self.authorize_calls))

    def test_tampered_published_chunk_is_rejected(self):
        self.stage()
        self.db.execute(
            "UPDATE knowledge_chunks SET text='forged content' WHERE ordinal=0"
        )
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeRetrievalError, "published_chunk_integrity_mismatch"):
            self.repo.search(
                session_token="live-session", workspace_id="workspace-a", query="alpha"
            )
        self.assertFalse(self.db.in_transaction)

    def test_tampered_published_term_index_is_rejected(self):
        self.stage()
        self.db.execute(
            "UPDATE knowledge_terms SET frequency=frequency+1 "
            "WHERE term='alpha'"
        )
        self.db.commit()
        with self.assertRaisesRegex(KnowledgeRetrievalError, "published_term_index_integrity_mismatch"):
            self.repo.search(
                session_token="live-session", workspace_id="workspace-a", query="alpha"
            )
        self.assertFalse(self.db.in_transaction)

    def test_rejects_ambient_transaction_and_unbounded_queries(self):
        self.db.execute("BEGIN")
        with self.assertRaisesRegex(KnowledgeRetrievalError, "requires_idle_connection"):
            self.repo.search(
                session_token="live-session", workspace_id="workspace-a", query="alpha"
            )
        self.db.rollback()
        with self.assertRaises(KnowledgeRetrievalError):
            self.repo.search(
                session_token="live-session", workspace_id="workspace-a", query="a"
            )
        with self.assertRaises(KnowledgeRetrievalError):
            self.repo.search(
                session_token="live-session", workspace_id="workspace-a",
                query=" ".join(f"token{i}" for i in range(17)),
            )
        with self.assertRaises(KnowledgeRetrievalError):
            self.repo.search(
                session_token="live-session", workspace_id="workspace-a",
                query="alpha", limit=1000,
            )


if __name__ == "__main__":
    unittest.main()
