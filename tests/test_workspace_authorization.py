import tempfile
import unittest
from pathlib import Path

from core.auth import BuiltInAuthService
from core.workspace_membership import SQLiteWorkspaceMembershipStore, WorkspaceMembershipDenied
from core.workspace_authorization import WorkspaceAuthorizationPolicy


class WorkspaceAuthorizationPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.auth = BuiltInAuthService(
            str(Path(self.temp.name) / "auth.sqlite"), password_iterations=100_000,
        )
        self.global_admin = self.auth.bootstrap_admin("policy-admin", "a secure admin password")
        self.other_admin = self.auth.create_account("policy-other", "a secure other password")
        self.member = self.auth.create_account("policy-member", "a secure member password")
        self.policy = None
        self.store = SQLiteWorkspaceMembershipStore(
            self.auth.database_path,
            authorize=lambda actor, action, workspace: (
                self.policy.authorize_actor(actor, action, workspace)
                if self.policy is not None else False
            ),
        )
        self.policy = WorkspaceAuthorizationPolicy(
            self.auth, self.store,
            authorize_global=lambda user, action, workspace: (
                (user.role == "admin" or user.user_id == self.other_admin.user_id) and action == "workspace:create" and workspace is None
            ),
        )
        self.workspace_a = self.store.create_workspace(self.global_admin.user_id, "Workspace A")
        self.workspace_b = self.store.create_workspace(self.other_admin.user_id, "Workspace B")

    def tearDown(self):
        self.temp.cleanup()

    def test_global_admin_does_not_gain_authority_in_another_workspace(self):
        self.assertFalse(self.policy.authorize_user(
            self.global_admin, "workspace:members:manage", self.workspace_b,
        ))
        self.assertFalse(self.policy.authorize_user(
            self.global_admin, "workspace:audit:read", self.workspace_b,
        ))

    def test_workspace_member_cannot_manage_or_read_audit(self):
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.member.user_id,
        )
        self.assertFalse(self.policy.authorize_user(
            self.member, "workspace:members:manage", self.workspace_a,
        ))
        self.assertFalse(self.policy.authorize_user(
            self.member, "workspace:audit:read", self.workspace_a,
        ))
        self.assertTrue(self.policy.authorize_user(
            self.member, "workspace:members:read", None,
        ))

    def test_evaluation_permissions_follow_workspace_membership_role(self):
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.member.user_id,
        )
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.other_admin.user_id, "admin",
        )
        for user in (self.global_admin, self.other_admin, self.member):
            self.assertTrue(self.policy.authorize_user(
                user, "evaluations:read", self.workspace_a,
            ))
        self.assertTrue(self.policy.authorize_user(
            self.global_admin, "evaluations:manage", self.workspace_a,
        ))
        self.assertTrue(self.policy.authorize_user(
            self.other_admin, "evaluations:manage", self.workspace_a,
        ))
        self.assertFalse(self.policy.authorize_user(
            self.member, "evaluations:manage", self.workspace_a,
        ))
        self.assertFalse(self.policy.authorize_user(
            self.member, "evaluations:read", self.workspace_b,
        ))

    def test_membership_listing_cannot_read_another_users_workspaces(self):
        with self.assertRaises(WorkspaceMembershipDenied):
            self.store.list_active_memberships(
                self.global_admin.user_id, self.other_admin.user_id,
            )

    def test_only_workspace_owner_can_grant_admin(self):
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.member.user_id,
        )
        with self.assertRaises(WorkspaceMembershipDenied):
            self.store.add_member(
                self.member.user_id, self.workspace_a, self.other_admin.user_id, "admin",
            )
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.other_admin.user_id, "admin",
        )

    def test_unknown_action_and_disabled_workspace_fail_closed(self):
        self.assertFalse(self.policy.authorize_user(
            self.global_admin, "workspace:superuser", self.workspace_a,
        ))
        self.store.disable_workspace(self.global_admin.user_id, self.workspace_a)
        self.assertFalse(self.policy.authorize_user(
            self.global_admin, "workspace:members:manage", self.workspace_a,
        ))

    def test_disabled_account_and_nonmember_are_denied(self):
        self.assertFalse(self.policy.authorize_user(
            self.other_admin, "workspace:members:manage", self.workspace_a,
        ))
        self.auth.disable_user(self.global_admin.user_id)
        self.assertFalse(self.policy.authorize_user(
            self.global_admin, "workspace:disable", self.workspace_a,
        ))

    def test_recurring_automation_permissions_are_workspace_scoped(self):
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.member.user_id,
        )
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.other_admin.user_id, "admin",
        )
        for user in (self.global_admin, self.other_admin, self.member):
            self.assertTrue(self.policy.authorize_user(
                user, "automation:read", self.workspace_a,
            ))
        for user in (self.global_admin, self.other_admin):
            self.assertTrue(self.policy.authorize_user(
                user, "automation:manage", self.workspace_a,
            ))
            self.assertTrue(self.policy.authorize_user(
                user, "automation:run", self.workspace_a,
            ))
        self.assertFalse(self.policy.authorize_user(
            self.member, "automation:manage", self.workspace_a,
        ))
        self.assertFalse(self.policy.authorize_user(
            self.member, "automation:run", self.workspace_a,
        ))
        self.assertFalse(self.policy.authorize_user(
            self.member, "automation:read", self.workspace_b,
        ))

    def test_workspace_membership_does_not_grant_oauth_or_mcp_credential_access(self):
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.member.user_id,
        )
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.other_admin.user_id, "admin",
        )
        # OAuth grants and MCP policy are still user-owned. Workspace membership
        # must not silently widen access to credentials or connected services.
        for user in (self.global_admin, self.other_admin, self.member):
            for action in (
                "oauth:read", "oauth:manage",
                "mcp:read", "mcp:manage",
                "integrations:credentials:read",
            ):
                self.assertFalse(self.policy.authorize_user(
                    user, action, self.workspace_a,
                ), (user.user_id, action))

    def test_workspace_integration_metadata_and_management_permissions_are_separate(self):
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.member.user_id,
        )
        self.store.add_member(
            self.global_admin.user_id, self.workspace_a, self.other_admin.user_id, "admin",
        )
        self.assertTrue(self.policy.authorize_user(
            self.member, "integrations:read", self.workspace_a,
        ))
        self.assertFalse(self.policy.authorize_user(
            self.member, "integrations:manage", self.workspace_a,
        ))
        self.assertTrue(self.policy.authorize_user(
            self.global_admin, "integrations:manage", self.workspace_a,
        ))
        self.assertTrue(self.policy.authorize_user(
            self.other_admin, "integrations:manage", self.workspace_a,
        ))
        self.assertFalse(self.policy.authorize_user(
            self.member, "integrations:read", self.workspace_b,
        ))


if __name__ == "__main__":
    unittest.main()
