import sqlite3
import tempfile
import unittest
from types import SimpleNamespace

from core.workspace_session_authorizer import FreshWorkspaceAuthorizer
from knowledge.posix_source_verifier import PosixKnowledgeSourceVerifier
from knowledge.runtime_dependencies import build_knowledge_core_read_dependencies
from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository
from knowledge.sqlite_repository import initialize_knowledge_schema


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

    def test_factory_composes_repository_authorizer_and_secure_source_verifier(self):
        dependencies = build_knowledge_core_read_dependencies(
            self.db,
            **self.callbacks(),
            trusted_mount_topology=True,
        )
        self.assertIsInstance(dependencies.repository, KnowledgeGenerationRepository)
        self.assertIsInstance(dependencies.authorizer, FreshWorkspaceAuthorizer)
        self.assertIsInstance(dependencies.source_verifier, PosixKnowledgeSourceVerifier)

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


if __name__ == "__main__":
    unittest.main()
