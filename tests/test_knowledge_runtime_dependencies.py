import sqlite3
import tempfile
import unittest
from types import SimpleNamespace

from core.authorization import Principal
from core.workspace_session_authorizer import FreshWorkspaceAuthorizer
from knowledge.posix_source_verifier import PosixKnowledgeSourceVerifier
from knowledge.runtime_dependencies import (
    build_knowledge_core_read_dependencies,
    build_sqlite_knowledge_authorization_callbacks,
)
from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository
from knowledge.sqlite_repository import initialize_knowledge_schema


class TrackingConnection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.was_closed = False

    def close(self):
        self.was_closed = True
        super().close()


class KnowledgeRuntimeDependencyFactoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        initialize_knowledge_schema(self.db)
        self.tempdir = tempfile.TemporaryDirectory()
        self.audit_events = []

    def tearDown(self):
        self.tempdir.cleanup()
        self.db.close()

    def callbacks(self):
        return {
            "resolve_session": lambda token: SimpleNamespace(user_id="user-a"),
            "membership_check": lambda actor, workspace, source, action, revision: True,
            "authorization_audit": lambda event: self.audit_events.append(event),
            "workspace_root_resolver": lambda workspace: self.tempdir.name,
            "policy_revision_resolver": lambda workspace, source: "policy-1",
            "verify_parsed_chunks": lambda source, parser, version, chunks: True,
        }

    def test_sqlite_authorization_callbacks_read_current_grants_and_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/knowledge.sqlite"
            setup = sqlite3.connect(path)
            initialize_knowledge_schema(setup)
            setup.execute(
                "INSERT INTO knowledge_scopes VALUES (?,?,?,?,?,?,?)",
                ("scope-a", "owner-a", "workspace-a", "policy-1", "active", "now", "now"),
            )
            setup.execute(
                "INSERT INTO knowledge_sources VALUES (?,?,?,?,?,?,?,?,?)",
                ("source-a", "scope-a", "owner-a", "workspace-a", "docs/a.txt",
                 "device:inode", "pending", "now", "now"),
            )
            setup.execute(
                "INSERT INTO knowledge_workspace_memberships VALUES (?,?,?,?,?,?)",
                ("workspace-a", "user-a", "member", "active", "now", "now"),
            )
            setup.execute(
                "INSERT INTO knowledge_source_grants VALUES (?,?,?,?,?,?,?,?,?)",
                ("grant-a", "source-a", "scope-a", "workspace-a", "user-a",
                 "knowledge:read", "active", "now", "now"),
            )
            setup.commit()
            setup.close()

            callbacks = build_sqlite_knowledge_authorization_callbacks(
                lambda: sqlite3.connect(path)
            )
            self.assertTrue(callbacks.membership_check(
                "user-a", "workspace-a", "source-a", "knowledge:read", "policy-1"
            ))
            self.assertFalse(callbacks.membership_check(
                "user-a", "workspace-a", "source-a", "knowledge:read", "stale-policy"
            ))
            self.assertEqual(
                callbacks.policy_revision_resolver("workspace-a", "source-a"),
                "policy-1",
            )
            callbacks.authorization_audit({
                "actor_id": "user-a", "workspace_id": "workspace-a",
                "resource_id": "source-a", "action": "knowledge:read",
                "outcome": "allowed",
            })
            audit = sqlite3.connect(path)
            row = audit.execute(
                "SELECT actor_id, workspace_id, target_id, outcome "
                "FROM knowledge_authorization_audit"
            ).fetchone()
            audit.close()
            self.assertEqual(row, ("user-a", "workspace-a", "source-a", "allowed"))

            revoke = sqlite3.connect(path)
            revoke.execute(
                "UPDATE knowledge_source_grants SET status='revoked' WHERE grant_id='grant-a'"
            )
            revoke.commit()
            revoke.close()
            self.assertFalse(callbacks.membership_check(
                "user-a", "workspace-a", "source-a", "knowledge:read", "policy-1"
            ))

    def test_workspace_resolver_requires_exactly_one_active_membership(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/knowledge.sqlite"
            setup = sqlite3.connect(path)
            initialize_knowledge_schema(setup)
            callbacks = build_sqlite_knowledge_authorization_callbacks(
                lambda: sqlite3.connect(path)
            )
            self.assertIsNone(callbacks.workspace_resolver(SimpleNamespace(user_id="user-a")))
            self.assertIsNone(callbacks.workspace_resolver(Principal("user-a", "human")))
            self.assertIsNone(callbacks.workspace_resolver("user-a"))
            self.assertIsNone(callbacks.workspace_resolver(SimpleNamespace(user_id="")))

            class BrokenPrincipal:
                @property
                def user_id(self):
                    raise RuntimeError("identity backend unavailable")

            self.assertIsNone(callbacks.workspace_resolver(BrokenPrincipal()))
            self.assertIsNone(callbacks.workspace_resolver(
                SimpleNamespace(user_id="x" * 201)
            ))
            self.assertIsNone(callbacks.workspace_resolver(
                SimpleNamespace(user_id="user\x00a")
            ))

            setup.executemany(
                "INSERT INTO knowledge_workspace_memberships VALUES (?,?,?,?,?,?)",
                [
                    ("workspace-a", "user-a", "member", "active", "now", "now"),
                    ("workspace-b", "user-a", "member", "active", "now", "now"),
                ],
            )
            setup.commit()
            self.assertIsNone(callbacks.workspace_resolver(SimpleNamespace(user_id="user-a")))
            self.assertIsNone(callbacks.workspace_resolver(Principal("user-a", "human")))

            setup.execute(
                "UPDATE knowledge_workspace_memberships SET status='revoked' "
                "WHERE workspace_id='workspace-b' AND user_id='user-a'"
            )
            setup.commit()
            self.assertEqual(callbacks.workspace_resolver(SimpleNamespace(user_id="user-a")), "workspace-a")
            self.assertEqual(callbacks.workspace_resolver(Principal("user-a", "human")), "workspace-a")
            self.assertIsNone(callbacks.workspace_resolver(Principal("user-a", "workload")))
            self.assertIsNone(callbacks.workspace_resolver(Principal("user-a", "service")))

            setup.execute(
                "UPDATE knowledge_workspace_memberships SET status='revoked' "
                "WHERE workspace_id='workspace-a' AND user_id='user-a'"
            )
            setup.commit()
            self.assertIsNone(callbacks.workspace_resolver(SimpleNamespace(user_id="user-a")))
            self.assertIsNone(callbacks.workspace_resolver(Principal("user-a", "human")))
            setup.close()

    def test_sqlite_authorization_callbacks_fail_closed_on_connection_factory_error(self):
        callbacks = build_sqlite_knowledge_authorization_callbacks(
            lambda: (_ for _ in ()).throw(sqlite3.OperationalError("offline"))
        )
        with self.assertRaises(sqlite3.OperationalError):
            callbacks.membership_check(
                "user-a", "workspace-a", "source-a", "knowledge:read", "policy-1"
            )

    def test_workspace_resolver_denies_when_database_is_unavailable(self):
        callbacks = build_sqlite_knowledge_authorization_callbacks(
            lambda: (_ for _ in ()).throw(sqlite3.OperationalError("offline"))
        )
        self.assertIsNone(
            callbacks.workspace_resolver(SimpleNamespace(user_id="user-a"))
        )

    def test_workspace_resolver_denies_when_schema_is_not_current(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/knowledge.sqlite"
            setup = sqlite3.connect(path)
            setup.execute("PRAGMA user_version=3")
            setup.commit()
            setup.close()
            opened = []
            def connect():
                connection = sqlite3.connect(path, factory=TrackingConnection)
                opened.append(connection)
                return connection

            callbacks = build_sqlite_knowledge_authorization_callbacks(connect)
            self.assertIsNone(
                callbacks.workspace_resolver(SimpleNamespace(user_id="user-a"))
            )
            self.assertEqual(len(opened), 1)
            self.assertTrue(opened[0].was_closed)

    def test_factory_composes_repository_authorizer_and_secure_source_verifier(self):
        dependencies = build_knowledge_core_read_dependencies(
            self.db,
            **self.callbacks(),
            trusted_mount_topology=True,
        )
        self.assertIsInstance(dependencies.repository, KnowledgeGenerationRepository)
        self.assertIsInstance(dependencies.authorizer, FreshWorkspaceAuthorizer)
        self.assertIsInstance(dependencies.source_verifier, PosixKnowledgeSourceVerifier)

    def test_factory_requires_schema_v4(self):
        self.db.execute("PRAGMA user_version=3")
        with self.assertRaisesRegex(RuntimeError, "schema_v4"):
            build_knowledge_core_read_dependencies(
                self.db,
                **self.callbacks(),
                trusted_mount_topology=True,
            )

    def test_factory_requires_sqlite_foreign_keys(self):
        self.db.execute("PRAGMA foreign_keys=OFF")
        with self.assertRaisesRegex(RuntimeError, "foreign_keys"):
            build_knowledge_core_read_dependencies(
                self.db,
                **self.callbacks(),
                trusted_mount_topology=True,
            )

    def test_factory_refuses_unattested_mount_topology(self):
        with self.assertRaisesRegex(ValueError, "mount topology"):
            build_knowledge_core_read_dependencies(
                self.db,
                **self.callbacks(),
                trusted_mount_topology=False,
            )

    def test_factory_requires_each_authoritative_host_callback(self):
        callbacks = self.callbacks()
        callbacks["membership_check"] = None
        with self.assertRaisesRegex(TypeError, "callbacks"):
            build_knowledge_core_read_dependencies(
                self.db,
                **callbacks,
                trusted_mount_topology=True,
            )

    def test_factory_requires_an_idle_migrated_knowledge_connection(self):
        self.db.execute("BEGIN")
        try:
            with self.assertRaisesRegex(Exception, "idle"):
                build_knowledge_core_read_dependencies(
                    self.db,
                    **self.callbacks(),
                    trusted_mount_topology=True,
                )
        finally:
            self.db.rollback()


    def test_denial_audit_failure_does_not_escape_backend_exception(self):
        authorizer = FreshWorkspaceAuthorizer(
            resolve_session=lambda token: None,
            membership_check=lambda actor, workspace, source, action, revision: False,
            audit=lambda event: (_ for _ in ()).throw(
                RuntimeError("private audit backend detail")
            ),
        )
        with self.assertRaisesRegex(
            PermissionError, "workspace authorization unavailable"
        ) as raised:
            authorizer.authorize(
                session_token="session-token",
                workspace_id="workspace-a",
                resource_id="source-a",
                action="knowledge:read",
                policy_revision="policy-1",
            )
        self.assertNotIn("private audit backend detail", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
