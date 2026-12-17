import sqlite3
import unittest

import knowledge.sqlite_repository as schema_module

from knowledge.sqlite_authorization import KnowledgeAuthorizationRepository
from knowledge.sqlite_authorization_management import (
    KnowledgeAuthorizationManager, KnowledgeAuthorizationManagementError,
)

from knowledge.sqlite_repository import (
    KNOWLEDGE_SCHEMA_VERSION, KnowledgeSchemaError, initialize_knowledge_schema,
)


class KnowledgeSQLiteSchemaTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.assertEqual(initialize_knowledge_schema(self.db), KNOWLEDGE_SCHEMA_VERSION)

    def tearDown(self):
        self.db.close()

    def insert_source(self):
        self.db.execute("INSERT INTO knowledge_scopes VALUES (?,?,?,?,?,?,?)",
                        ("scope-a","owner-a","workspace-a","policy-1","active","now","now"))
        self.db.execute("INSERT INTO knowledge_sources VALUES (?,?,?,?,?,?,?,?,?)",
                        ("source-a","scope-a","owner-a","workspace-a","docs/a.md",
                         "identity-a","pending","now","now"))
        # The authorization manager owns its BEGIN IMMEDIATE transaction.
        # Commit fixture setup so tests exercise manager behavior, not a caller
        # transaction left open by sqlite3's implicit DML transaction.
        self.db.commit()

    def insert_generation(self, gid, state="staging"):
        self.db.execute("""INSERT INTO knowledge_generations
            (generation_id,source_id,scope_id,content_sha256,manifest_sha256,
             parser_id,parser_version,chunker_id,chunker_version,state,chunk_count,created_at)
            VALUES (?,'source-a','scope-a',?,?,'plain','1','fixed','1',?,0,'now')""",
            (gid,"a"*64,"b"*64,state))

    def test_v1_database_migrates_atomically_to_v4_schema(self):
        db = sqlite3.connect(":memory:")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(schema_module._SCHEMA_V1)
        db.execute("PRAGMA user_version=1")
        self.assertEqual(initialize_knowledge_schema(db), 4)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
        names = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        self.assertIn("knowledge_workspace_memberships", names)
        self.assertIn("knowledge_source_grants", names)
        self.assertEqual(initialize_knowledge_schema(db), 4)
        db.close()

    def test_failed_v1_to_v4_migration_rolls_back_and_can_retry(self):
        # Avoid reusing statements prepared while a temporary authorizer is installed.
        db = sqlite3.connect(":memory:", cached_statements=0)
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(schema_module._SCHEMA_V1)
        db.execute("PRAGMA user_version=1")

        def deny_v2_index(action, arg1, arg2, database, trigger):
            if action == sqlite3.SQLITE_CREATE_INDEX and arg1 == "knowledge_sources_source_workspace":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny_v2_index)
        with self.assertRaisesRegex(KnowledgeSchemaError, "v4_migration_failed"):
            initialize_knowledge_schema(db)
        db.set_authorizer(lambda *args: sqlite3.SQLITE_OK)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertIsNone(db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='knowledge_workspace_memberships'"
        ).fetchone())
        self.assertEqual(initialize_knowledge_schema(db), 4)
        db.close()

    def test_failed_v2_to_v4_migration_rolls_back_and_can_retry(self):
        # Avoid reusing statements prepared while a temporary authorizer is installed.
        db = sqlite3.connect(":memory:", cached_statements=0)
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(schema_module._SCHEMA_V1 + schema_module._SCHEMA_V2)
        db.execute("PRAGMA user_version=2")

        def deny_v3_trigger(action, arg1, arg2, database, trigger):
            if action == sqlite3.SQLITE_CREATE_TRIGGER and arg1 == "knowledge_source_active_requires_activation_insert":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny_v3_trigger)
        with self.assertRaisesRegex(KnowledgeSchemaError, "v4_migration_failed"):
            initialize_knowledge_schema(db)
        db.set_authorizer(lambda *args: sqlite3.SQLITE_OK)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertIsNone(db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='knowledge_source_active_requires_activation_insert'"
        ).fetchone())
        self.assertEqual(initialize_knowledge_schema(db), 4)
        db.close()

    def test_v3_database_migrates_to_v4_generation_inputs(self):
        db = sqlite3.connect(":memory:")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(schema_module._SCHEMA_V1 + schema_module._SCHEMA_V2 + schema_module._SCHEMA_V3)
        db.execute("PRAGMA user_version=3")
        self.assertEqual(initialize_knowledge_schema(db), 4)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
        columns = {row[1] for row in db.execute("PRAGMA table_info(knowledge_generation_inputs)")}
        self.assertEqual(columns, {
            "generation_id", "source_id", "scope_id", "relative_path",
            "source_file_identity", "source_byte_count", "expected_generation_id",
            "expected_file_identity", "manifest_version",
        })
        self.assertEqual(initialize_knowledge_schema(db), 4)
        db.close()

    def test_failed_v3_to_v4_migration_rolls_back_and_can_retry(self):
        # Avoid reusing statements prepared while a temporary authorizer is installed.
        db = sqlite3.connect(":memory:", cached_statements=0)
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(schema_module._SCHEMA_V1 + schema_module._SCHEMA_V2 + schema_module._SCHEMA_V3)
        db.execute("PRAGMA user_version=3")

        def deny_v4_table(action, arg1, arg2, database, trigger):
            if action == sqlite3.SQLITE_CREATE_TABLE and arg1 == "knowledge_generation_inputs":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny_v4_table)
        with self.assertRaisesRegex(KnowledgeSchemaError, "v4_migration_failed"):
            initialize_knowledge_schema(db)
        db.set_authorizer(lambda *args: sqlite3.SQLITE_OK)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertIsNone(db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='knowledge_generation_inputs'"
        ).fetchone())
        self.assertEqual(initialize_knowledge_schema(db), 4)
        db.close()

    def test_schema_is_idempotent_and_foreign_keys_enabled(self):
        self.assertEqual(initialize_knowledge_schema(self.db), KNOWLEDGE_SCHEMA_VERSION)
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], KNOWLEDGE_SCHEMA_VERSION)
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)


    def test_version_one_schema_missing_trigger_is_rejected(self):
        self.db.execute("DROP TRIGGER knowledge_activation_insert_publishes_generation")
        with self.assertRaisesRegex(KnowledgeSchemaError, "definition_mismatch"):
            initialize_knowledge_schema(self.db)

    def test_version_one_schema_rejects_replaced_trigger_definition(self):
        self.db.execute("DROP TRIGGER knowledge_activation_insert_publishes_generation")
        self.db.execute("""
            CREATE TRIGGER knowledge_activation_insert_publishes_generation
            BEFORE INSERT ON knowledge_source_activation
            BEGIN SELECT 1; END
        """)
        with self.assertRaisesRegex(KnowledgeSchemaError, "definition_mismatch"):
            initialize_knowledge_schema(self.db)

    def test_version_one_schema_rejects_replaced_index_definition(self):
        self.db.execute("DROP INDEX knowledge_chunks_scope_generation")
        self.db.execute(
            "CREATE INDEX knowledge_chunks_scope_generation "
            "ON knowledge_chunks(generation_id)"
        )
        with self.assertRaisesRegex(KnowledgeSchemaError, "definition_mismatch"):
            initialize_knowledge_schema(self.db)

    def test_version_one_schema_rejects_unexpected_knowledge_view(self):
        self.db.execute(
            "CREATE VIEW knowledge_shadow AS SELECT scope_id FROM knowledge_scopes"
        )
        with self.assertRaisesRegex(KnowledgeSchemaError, "definition_mismatch"):
            initialize_knowledge_schema(self.db)

    def test_schema_initialization_does_not_commit_caller_transaction(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE caller_data(value TEXT)")
        db.execute("INSERT INTO caller_data VALUES ('uncommitted')")
        self.assertTrue(db.in_transaction)
        with self.assertRaisesRegex(KnowledgeSchemaError, "idle_connection"):
            initialize_knowledge_schema(db)
        self.assertTrue(db.in_transaction)
        db.rollback()
        self.assertEqual(db.execute("SELECT * FROM caller_data").fetchall(), [])
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
        db.close()

    def test_partial_unversioned_schema_is_rejected(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE knowledge_partial(id TEXT)")
        with self.assertRaises(KnowledgeSchemaError):
            initialize_knowledge_schema(db)
        db.close()

    def test_failed_migration_rolls_back_all_schema_objects(self):
        # Avoid reusing statements prepared while a temporary authorizer is installed.
        db = sqlite3.connect(":memory:", cached_statements=0)

        def deny_index(action, arg1, arg2, database, trigger):
            if action == sqlite3.SQLITE_CREATE_INDEX and arg1 == "knowledge_chunks_scope_generation":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny_index)
        with self.assertRaises(KnowledgeSchemaError):
            initialize_knowledge_schema(db)
        db.set_authorizer(lambda *args: sqlite3.SQLITE_OK)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
        self.assertEqual(db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'knowledge_%'"
        ).fetchall(), [])
        self.assertEqual(initialize_knowledge_schema(db), KNOWLEDGE_SCHEMA_VERSION)
        db.close()

    def test_newer_schema_is_rejected(self):
        db = sqlite3.connect(":memory:")
        db.execute("PRAGMA user_version=999")
        with self.assertRaises(KnowledgeSchemaError):
            initialize_knowledge_schema(db)
        db.close()

    def test_composite_scope_foreign_key_rejects_spoofed_owner(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO knowledge_sources VALUES (?,?,?,?,?,?,?,?,?)",
                ("bad","missing","attacker","workspace","a.md","id","pending","now","now"))

    def test_only_one_active_generation_per_source(self):
        self.insert_source()
        self.insert_generation("g1")
        self.db.execute("INSERT INTO knowledge_source_activation VALUES (?,?,?,?)",
                        ("source-a","scope-a","g1","t1"))
        self.assertEqual(self.db.execute(
            "SELECT state FROM knowledge_generations WHERE generation_id='g1'"
        ).fetchone(), ("active",))
        self.insert_generation("g2")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO knowledge_source_activation VALUES (?,?,?,?)",
                            ("source-a","scope-a","g2","t2"))
        self.assertEqual(self.db.execute(
            "SELECT state FROM knowledge_generations WHERE generation_id='g2'"
        ).fetchone(), ("staging",))

    def test_activation_publishes_only_staging_generation_and_exact_scope(self):
        self.insert_source()
        self.insert_generation("g1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE knowledge_generations SET state='active' WHERE generation_id='g1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO knowledge_source_activation VALUES (?,?,?,?)",
                            ("source-a","wrong-scope","g1","now"))
        self.db.execute("INSERT INTO knowledge_source_activation VALUES (?,?,?,?)",
                        ("source-a","scope-a","g1","now"))
        self.assertEqual(self.db.execute(
            "SELECT state,activated_at FROM knowledge_generations WHERE generation_id='g1'"
        ).fetchone(), ("active","now"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE knowledge_source_activation SET generation_id='g1' WHERE source_id='source-a'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE knowledge_generations SET state='superseded' WHERE generation_id='g1'")

    def test_active_source_requires_matching_active_activation(self):
        self.db.execute("INSERT INTO knowledge_scopes VALUES (?,?,?,?,?,?,?)",
                        ("scope-a","owner-a","workspace-a","policy-1","active","now","now"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO knowledge_sources VALUES (?,?,?,?,?,?,?,?,?)",
                ("source-a","scope-a","owner-a","workspace-a","docs/a.md",
                 "identity-a","active","now","now"))
        # The rejected source insert leaves the independently-created scope.
        # Remove it before the shared fixture recreates the scope/source pair.
        self.db.execute("DELETE FROM knowledge_scopes WHERE scope_id='scope-a'")
        self.db.commit()
        self.insert_source()
        self.insert_generation("g1")
        self.db.execute("INSERT INTO knowledge_source_activation VALUES (?,?,?,?)",
                        ("source-a","scope-a","g1","now"))
        self.db.execute("UPDATE knowledge_sources SET status='active' WHERE source_id='source-a'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM knowledge_source_activation WHERE source_id='source-a'")
        self.db.execute("UPDATE knowledge_sources SET status='stale' WHERE source_id='source-a'")
        self.db.execute("DELETE FROM knowledge_source_activation WHERE source_id='source-a'")
        self.db.execute("UPDATE knowledge_generations SET state='superseded' WHERE generation_id='g1'")

    def test_v2_migration_rejects_orphan_active_generation_without_mutating_schema(self):
        db = sqlite3.connect(":memory:")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(schema_module._SCHEMA_V1 + schema_module._SCHEMA_V2)
        db.execute("INSERT INTO knowledge_scopes VALUES (?,?,?,?,?,?,?)",
                   ("scope-a","owner-a","workspace-a","policy-1","active","now","now"))
        db.execute("INSERT INTO knowledge_sources VALUES (?,?,?,?,?,?,?,?,?)",
                   ("source-a","scope-a","owner-a","workspace-a","docs/a.md",
                    "identity-a","active","now","now"))
        # Simulate a legacy v2 database with an invalid active generation.
        # Preserve the exact trigger DDL so the schema-definition check remains valid.
        guard_sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' "
            "AND name='knowledge_generation_insert_cannot_be_active'"
        ).fetchone()[0]
        db.execute("DROP TRIGGER knowledge_generation_insert_cannot_be_active")
        db.execute("""INSERT INTO knowledge_generations
            (generation_id,source_id,scope_id,content_sha256,manifest_sha256,
             parser_id,parser_version,chunker_id,chunker_version,state,chunk_count,created_at)
            VALUES ('g1','source-a','scope-a',?,?,'plain','1','fixed','1','active',0,'now')""",
            ("a"*64,"b"*64))
        db.execute(guard_sql)
        db.execute("PRAGMA user_version=2")
        # The migration API deliberately rejects caller-owned open transactions.
        # Commit the legacy fixture before asking it to inspect/migrate the schema.
        db.commit()
        with self.assertRaisesRegex(KnowledgeSchemaError, "activation_state_inconsistent"):
            initialize_knowledge_schema(db)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertIsNone(db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='trigger' "
            "AND name='knowledge_source_active_requires_activation_insert'"
        ).fetchone())
        db.close()

    def test_v2_database_migrates_to_v4_activation_invariant(self):
        db = sqlite3.connect(":memory:")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(schema_module._SCHEMA_V1 + schema_module._SCHEMA_V2)
        db.execute("PRAGMA user_version=2")
        self.assertEqual(initialize_knowledge_schema(db), 4)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
        self.assertIsNotNone(db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='trigger' "
            "AND name='knowledge_active_activation_cannot_be_removed'"
        ).fetchone())
        db.close()

    def test_chunks_cannot_cross_source_or_scope(self):
        self.insert_source()
        self.insert_generation("g1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO knowledge_chunks VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("c1","source-a","other-scope","g1",0,"private","c"*64,0,7,"now"))

    def test_chunk_ordinals_are_unique_per_generation(self):
        self.insert_source()
        self.insert_generation("g1")
        values=("c1","source-a","scope-a","g1",0,"first","c"*64,0,5,"now")
        self.db.execute("INSERT INTO knowledge_chunks VALUES (?,?,?,?,?,?,?,?,?,?)", values)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO knowledge_chunks VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("c2","source-a","scope-a","g1",0,"duplicate","d"*64,6,15,"now"))

    def test_lexical_terms_cannot_spoof_chunk_scope_or_generation(self):
        self.insert_source()
        self.insert_generation("g1")
        self.db.execute("INSERT INTO knowledge_chunks VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("c1","source-a","scope-a","g1",0,"evidence","c"*64,0,8,"now"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO knowledge_terms VALUES (?,?,?,?,?,?)",
                ("another-scope","source-a","g1","c1","evidence",1))

    def test_generation_promotion_is_atomic(self):
        self.insert_source()
        self.insert_generation("g1")
        self.db.execute("INSERT INTO knowledge_source_activation VALUES (?,?,?,?)",
                        ("source-a", "scope-a", "g1", "t1"))
        self.db.execute("UPDATE knowledge_sources SET status='active' WHERE source_id='source-a'")
        self.insert_generation("g2", "staging")
        self.db.commit()

        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("UPDATE knowledge_sources SET status='stale' WHERE source_id='source-a'")
        self.db.execute("DELETE FROM knowledge_source_activation WHERE source_id='source-a'")
        self.db.execute("UPDATE knowledge_generations SET state='superseded' WHERE generation_id='g1'")
        self.db.execute("INSERT INTO knowledge_source_activation VALUES (?,?,?,?)",
                        ("source-a", "scope-a", "g2", "t2"))
        self.db.execute("UPDATE knowledge_sources SET status='active' WHERE source_id='source-a'")
        self.db.commit()

        active = self.db.execute(
            "SELECT generation_id FROM knowledge_source_activation WHERE source_id='source-a'"
        ).fetchone()
        self.assertEqual(active, ("g2",))
        states = dict(self.db.execute(
            "SELECT generation_id,state FROM knowledge_generations WHERE source_id='source-a'"
        ).fetchall())
        self.assertEqual(states, {"g1": "superseded", "g2": "active"})

    def test_failed_generation_promotion_rolls_back_to_old_generation(self):
        self.insert_source()
        self.insert_generation("g1")
        self.db.execute("INSERT INTO knowledge_source_activation VALUES (?,?,?,?)",
                        ("source-a", "scope-a", "g1", "t1"))
        self.db.execute("UPDATE knowledge_sources SET status='active' WHERE source_id='source-a'")
        self.insert_generation("g2", "staging")
        self.db.commit()

        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("UPDATE knowledge_sources SET status='stale' WHERE source_id='source-a'")
        self.db.execute("DELETE FROM knowledge_source_activation WHERE source_id='source-a'")
        self.db.execute("UPDATE knowledge_generations SET state='superseded' WHERE generation_id='g1'")
        self.db.rollback()

        active = self.db.execute(
            "SELECT generation_id FROM knowledge_source_activation WHERE source_id='source-a'"
        ).fetchone()
        self.assertEqual(active, ("g1",))
        states = dict(self.db.execute(
            "SELECT generation_id,state FROM knowledge_generations WHERE source_id='source-a'"
        ).fetchall())
        self.assertEqual(states, {"g1": "active", "g2": "staging"})

    def _insert_authorization_fixtures(self):
        self.insert_source()
        self.db.execute(
            "INSERT INTO knowledge_workspace_memberships VALUES (?,?,?,?,?,?)",
            ("workspace-a", "user-a", "member", "active", "now", "now"),
        )
        self.db.execute(
            "INSERT INTO knowledge_source_grants VALUES (?,?,?,?,?,?,?,?,?)",
            ("grant-a", "source-a", "scope-a", "workspace-a", "user-a",
             "knowledge:read", "active", "now", "now"),
        )

    def test_source_authorization_requires_active_membership_and_exact_grant(self):
        self._insert_authorization_fixtures()
        repository = KnowledgeAuthorizationRepository(self.db)
        self.assertTrue(repository.is_authorized(
            "user-a", "workspace-a", "source-a", "knowledge:read", "policy-1"
        ))
        self.assertFalse(repository.is_authorized(
            "user-a", "workspace-a", "source-a", "knowledge:ingest", "policy-1"
        ))
        self.assertFalse(repository.is_authorized(
            "user-a", "workspace-a", "source-a", "knowledge:read", "stale-policy"
        ))
        self.assertFalse(repository.is_authorized(
            "user-b", "workspace-a", "source-a", "knowledge:read", "policy-1"
        ))
        self.assertFalse(repository.is_authorized(
            "user-a", "workspace-b", "source-a", "knowledge:read", "policy-1"
        ))

    def test_revoked_membership_or_source_grant_denies_access(self):
        self._insert_authorization_fixtures()
        repository = KnowledgeAuthorizationRepository(self.db)
        self.db.execute(
            "UPDATE knowledge_workspace_memberships SET status='revoked' "
            "WHERE workspace_id='workspace-a' AND user_id='user-a'"
        )
        self.assertFalse(repository.is_authorized(
            "user-a", "workspace-a", "source-a", "knowledge:read", "policy-1"
        ))
        self.db.execute(
            "UPDATE knowledge_workspace_memberships SET status='active' "
            "WHERE workspace_id='workspace-a' AND user_id='user-a'"
        )
        self.db.execute(
            "UPDATE knowledge_source_grants SET status='revoked' WHERE grant_id='grant-a'"
        )
        self.assertFalse(repository.is_authorized(
            "user-a", "workspace-a", "source-a", "knowledge:read", "policy-1"
        ))

    def test_source_grant_cannot_cross_workspace(self):
        self.insert_source()
        self.db.execute(
            "INSERT INTO knowledge_workspace_memberships VALUES (?,?,?,?,?,?)",
            ("workspace-b", "user-a", "member", "active", "now", "now"),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "INSERT INTO knowledge_source_grants VALUES (?,?,?,?,?,?,?,?,?)",
                ("grant-b", "source-a", "scope-a", "workspace-b", "user-a",
                 "knowledge:read", "active", "now", "now"),
            )

    def test_unknown_action_and_malformed_identity_fail_closed(self):
        self._insert_authorization_fixtures()
        repository = KnowledgeAuthorizationRepository(self.db)
        self.assertFalse(repository.is_authorized(
            "user-a", "workspace-a", "source-a", "workflow:approve", "policy-1"
        ))
        self.assertFalse(repository.is_authorized(
            "", "workspace-a", "source-a", "knowledge:read", "policy-1"
        ))

    def test_authenticated_owner_can_manage_membership_and_source_grants(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="user-a", role="member"
        )
        grant_id = manager.set_source_grant(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="user-a",
            source_id="source-a", action="knowledge:read",
        )
        self.assertTrue(grant_id)
        self.assertTrue(KnowledgeAuthorizationRepository(self.db).is_authorized(
            "user-a", "workspace-a", "source-a", "knowledge:read", "policy-1"
        ))
        events = self.db.execute(
            "SELECT action,outcome FROM knowledge_authorization_audit ORDER BY occurred_at,event_id"
        ).fetchall()
        self.assertEqual(len(events), 3)
        self.assertTrue(all(outcome == "allowed" for _, outcome in events))

    def test_management_requires_live_session_resolution(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db, resolve_session=lambda _token: None
        )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.bootstrap_workspace_owner(
                session_token="revoked-session", workspace_id="workspace-a",
                scope_id="scope-a",
            )
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM knowledge_workspace_memberships"
        ).fetchone()[0], 0)

    def test_session_revocation_before_commit_rolls_back_management_change(self):
        self.insert_source()
        calls = {"count": 0}
        def resolve(token):
            calls["count"] += 1
            if calls["count"] == 1:
                return type("Session", (), {"user_id": "owner-a"})()
            return None
        manager = KnowledgeAuthorizationManager(self.db, resolve_session=resolve)
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.bootstrap_workspace_owner(
                session_token="session-token", workspace_id="workspace-a",
                scope_id="scope-a",
            )
        self.assertEqual(calls["count"], 2)
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM knowledge_workspace_memberships"
        ).fetchone()[0], 0)
        self.assertEqual(self.db.execute(
            "SELECT outcome FROM knowledge_authorization_audit ORDER BY occurred_at DESC,event_id DESC LIMIT 1"
        ).fetchone()[0], "denied")

    def test_non_manager_cannot_change_membership_or_grants(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="user-a"
        )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.set_source_grant(
                session_token="user-a-token", workspace_id="workspace-a", user_id="user-a",
                source_id="source-a", action="knowledge:read",
            )
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM knowledge_source_grants"
        ).fetchone()[0], 0)

    def test_revoking_membership_revokes_all_source_grants(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="user-a"
        )
        manager.set_source_grant(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="user-a",
            source_id="source-a", action="knowledge:read",
        )
        manager.revoke_membership(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="user-a"
        )
        self.assertFalse(KnowledgeAuthorizationRepository(self.db).is_authorized(
            "user-a", "workspace-a", "source-a", "knowledge:read", "policy-1"
        ))
        self.assertEqual(self.db.execute(
            "SELECT status FROM knowledge_source_grants"
        ).fetchone()[0], "revoked")

    def test_audit_failure_rolls_back_membership_mutation(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        self.db.execute(
            """CREATE TRIGGER deny_authorization_audit
               BEFORE INSERT ON knowledge_authorization_audit
               BEGIN SELECT RAISE(ABORT,'audit unavailable'); END"""
        )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.bootstrap_workspace_owner(
                session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
            )
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM knowledge_workspace_memberships"
        ).fetchone()[0], 0)

    def test_denied_management_attempt_is_audited_after_rollback(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="user-a"
        )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.set_source_grant(
                session_token="user-a-token", workspace_id="workspace-a", user_id="user-a",
                source_id="source-a", action="knowledge:read",
            )
        event = self.db.execute(
            "SELECT action,outcome FROM knowledge_authorization_audit "
            "ORDER BY occurred_at DESC,event_id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(event, ("source_grant.set", "denied"))
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM knowledge_source_grants"
        ).fetchone()[0], 0)

    def test_admin_cannot_promote_or_revoke_another_admin(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a",
            user_id="admin-a", role="admin",
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a",
            user_id="member-a", role="member",
        )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.set_membership(
                session_token="admin-a-token", workspace_id="workspace-a",
                user_id="member-a", role="admin",
            )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.revoke_membership(
                session_token="admin-a-token", workspace_id="workspace-a",
                user_id="admin-a",
            )
        self.assertEqual(self.db.execute(
            "SELECT role,status FROM knowledge_workspace_memberships "
            "WHERE workspace_id='workspace-a' AND user_id='member-a'"
        ).fetchone(), ("member", "active"))
        self.assertEqual(self.db.execute(
            "SELECT role,status FROM knowledge_workspace_memberships "
            "WHERE workspace_id='workspace-a' AND user_id='admin-a'"
        ).fetchone(), ("admin", "active"))

    def test_revoking_already_revoked_membership_is_denied(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a",
            user_id="member-a", role="member",
        )
        manager.revoke_membership(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="member-a"
        )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.revoke_membership(
                session_token="owner-a-token", workspace_id="workspace-a", user_id="member-a"
            )
        self.assertEqual(self.db.execute(
            "SELECT status FROM knowledge_workspace_memberships "
            "WHERE workspace_id='workspace-a' AND user_id='member-a'"
        ).fetchone(), ("revoked",))
        self.assertEqual(self.db.execute(
            "SELECT outcome FROM knowledge_authorization_audit "
            "WHERE action='membership.revoke' ORDER BY rowid DESC LIMIT 1"
        ).fetchone(), ("denied",))

    def test_owner_can_restore_revoked_admin_membership(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a",
            user_id="admin-a", role="admin",
        )
        manager.revoke_membership(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="admin-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a",
            user_id="admin-a", role="admin",
        )
        self.assertEqual(self.db.execute(
            "SELECT role,status FROM knowledge_workspace_memberships "
            "WHERE workspace_id='workspace-a' AND user_id='admin-a'"
        ).fetchone(), ("admin", "active"))

    def test_admin_cannot_restore_revoked_admin_membership(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a",
            user_id="admin-a", role="admin",
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a",
            user_id="admin-b", role="admin",
        )
        manager.revoke_membership(
            session_token="owner-a-token", workspace_id="workspace-a", user_id="admin-a"
        )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.set_membership(
                session_token="admin-b-token", workspace_id="workspace-a",
                user_id="admin-a", role="admin",
            )
        self.assertEqual(self.db.execute(
            "SELECT role,status FROM knowledge_workspace_memberships "
            "WHERE workspace_id='workspace-a' AND user_id='admin-a'"
        ).fetchone(), ("admin", "revoked"))

    def test_admin_cannot_demote_another_admin(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a",
            user_id="admin-a", role="admin",
        )
        manager.set_membership(
            session_token="owner-a-token", workspace_id="workspace-a",
            user_id="admin-b", role="admin",
        )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.set_membership(
                session_token="admin-a-token", workspace_id="workspace-a",
                user_id="admin-b", role="member",
            )
        self.assertEqual(self.db.execute(
            "SELECT role,status FROM knowledge_workspace_memberships "
            "WHERE workspace_id='workspace-a' AND user_id='admin-b'"
        ).fetchone(), ("admin", "active"))

    def test_workspace_owner_membership_cannot_be_revoked(self):
        self.insert_source()
        manager = KnowledgeAuthorizationManager(
            self.db,
            resolve_session=lambda token: type(
                "Session", (), {"user_id": token.removesuffix("-token")}
            )(),
        )
        manager.bootstrap_workspace_owner(
            session_token="owner-a-token", workspace_id="workspace-a", scope_id="scope-a"
        )
        with self.assertRaises(KnowledgeAuthorizationManagementError):
            manager.revoke_membership(
                session_token="owner-a-token", workspace_id="workspace-a", user_id="owner-a"
            )

    def test_foreign_key_check_is_clean(self):
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
