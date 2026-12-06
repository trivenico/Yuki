import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.workspace_oauth_registry import (
    SQLiteWorkspaceOAuthRegistry, WorkspaceOAuthConsentRequired,
    WorkspaceOAuthRegistryDenied,
)


class WorkspaceOAuthRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.owner = SimpleNamespace(user_id="owner")
        self.admin = SimpleNamespace(user_id="admin")
        self.member = SimpleNamespace(user_id="member")
        self.allowed = {
            ("owner", "integrations:manage"),
            ("admin", "integrations:manage"),
            ("owner", "integrations:read"),
            ("admin", "integrations:read"),
            ("member", "integrations:read"),
            ("owner", "workspace:audit:read"),
            ("admin", "workspace:audit:read"),
        }
        self.workspace = "ws-" + "a" * 24
        self.registry = SQLiteWorkspaceOAuthRegistry(
            str(Path(self.temp.name) / "workspace-oauth.sqlite3"),
            authorize=lambda actor, action, workspace: (
                (actor.user_id, action) in self.allowed and workspace == self.workspace
            ),
            clock=lambda: 1000,
        )

    def grant(self, actor=None):
        actor = actor or self.owner
        self.registry.grant_consent(
            actor=actor, actor_id=actor.user_id, workspace_id=self.workspace,
            provider_id="provider", account_id="account", scopes=["profile:read", "jobs:read"],
        )

    def test_connection_requires_explicit_consent_and_scope_subset(self):
        with self.assertRaises(WorkspaceOAuthConsentRequired):
            self.registry.register(
                actor=self.owner, actor_id="owner", workspace_id=self.workspace,
                provider_id="provider", account_id="account", scopes=["jobs:read"],
            )
        self.grant()
        record = self.registry.register(
            actor=self.owner, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account", scopes=["jobs:read"],
        )
        self.assertEqual(record.scopes, ("jobs:read",))
        with self.assertRaises(WorkspaceOAuthConsentRequired):
            self.registry.register(
                actor=self.owner, actor_id="owner", workspace_id=self.workspace,
                provider_id="provider", account_id="account", scopes=["admin:write"],
            )

    def test_workspace_member_can_read_metadata_but_not_grant_consent(self):
        self.grant()
        self.registry.register(
            actor=self.owner, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account", scopes=["jobs:read"],
        )
        records = self.registry.list_for_member(actor=self.member, workspace_id=self.workspace)
        self.assertEqual(len(records), 1)
        with self.assertRaises(WorkspaceOAuthRegistryDenied):
            self.registry.grant_consent(
                actor=self.member, actor_id="member", workspace_id=self.workspace,
                provider_id="provider", account_id="other", scopes=["read"],
            )

    def test_revoke_consent_removes_visible_connection_and_is_idempotent(self):
        self.grant()
        self.registry.register(
            actor=self.owner, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account", scopes=["jobs:read"],
        )
        self.assertTrue(self.registry.revoke_consent(
            actor=self.owner, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        ))
        self.assertFalse(self.registry.revoke_consent(
            actor=self.owner, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        ))
        self.assertEqual(self.registry.list_for_member(
            actor=self.member, workspace_id=self.workspace,
        ), [])
        with self.assertRaises(WorkspaceOAuthConsentRequired):
            self.registry.register(
                actor=self.owner, actor_id="owner", workspace_id=self.workspace,
                provider_id="provider", account_id="account", scopes=["jobs:read"],
            )

    def test_audit_is_append_only_and_actor_identity_is_bound(self):
        with self.assertRaises(WorkspaceOAuthRegistryDenied):
            self.registry.grant_consent(
                actor=self.owner, actor_id="forged", workspace_id=self.workspace,
                provider_id="provider", account_id="account", scopes=["read"],
            )
        self.grant()
        events = self.registry.list_audit(
            actor=self.admin, workspace_id=self.workspace,
        )
        self.assertEqual([event.action for event in events], ["consent.granted"])
        with self.registry._connect() as db:
            with self.assertRaises(Exception):
                db.execute("UPDATE workspace_oauth_audit SET action='forged'")
            with self.assertRaises(Exception):
                db.execute("DELETE FROM workspace_oauth_audit")

    def test_cross_workspace_and_policy_failures_are_denied(self):
        with self.assertRaises(WorkspaceOAuthRegistryDenied):
            self.registry.list_for_member(
                actor=self.member, workspace_id="ws-" + "b" * 24,
            )
        broken = SQLiteWorkspaceOAuthRegistry(
            str(Path(self.temp.name) / "denied.sqlite3"),
            authorize=lambda *_: (_ for _ in ()).throw(RuntimeError()),
        )
        with self.assertRaises(WorkspaceOAuthRegistryDenied):
            broken.list_for_member(actor=self.owner, workspace_id=self.workspace)


if __name__ == "__main__":
    unittest.main()
