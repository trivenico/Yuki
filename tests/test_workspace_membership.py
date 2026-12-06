import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.auth import BuiltInAuthService
from core.workspace_membership import (
    SQLiteWorkspaceMembershipStore,
    WorkspaceMembershipDenied,
    WorkspaceMembershipConflict,
)


class WorkspaceMembershipStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.auth = BuiltInAuthService(
            str(Path(self.temp.name) / "auth.sqlite"),
            password_iterations=100_000,
        )
        self.owner = self.auth.bootstrap_admin("workspace-owner", "a secure owner password")
        self.member = self.auth.create_account("workspace-member", "a secure member password")
        self.other = self.auth.create_account("workspace-other", "a secure other password")
        self.allowed = True
        self.store = SQLiteWorkspaceMembershipStore(
            self.auth.database_path,
            authorize=lambda actor, action, workspace: self.allowed,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_membership_store_rejects_separate_database(self):
        with self.assertRaisesRegex(ValueError, "share the BuiltInAuthService database"):
            SQLiteWorkspaceMembershipStore(
                str(Path(self.temp.name) / "separate.sqlite"),
                authorize=lambda actor, action, workspace: True,
            )

    def test_workspace_creation_creates_owner_membership_atomically(self):
        workspace_id = self.store.create_workspace(self.owner.user_id, "Yuki Team")
        self.assertTrue(workspace_id.startswith("ws-"))
        self.assertEqual(
            self.store.resolve_unique_workspace_for_user(self.owner.user_id),
            workspace_id,
        )

    def test_member_add_and_revocation_change_owner_resolution(self):
        workspace_id = self.store.create_workspace(self.owner.user_id, "Yuki Team")
        self.store.add_member(self.owner.user_id, workspace_id, self.member.user_id)
        self.assertEqual(
            self.store.resolve_unique_workspace_for_user(self.member.user_id),
            workspace_id,
        )
        self.assertTrue(
            self.store.revoke_member(self.owner.user_id, workspace_id, self.member.user_id)
        )
        self.assertIsNone(
            self.store.resolve_unique_workspace_for_user(self.member.user_id)
        )

    def test_multiple_active_workspaces_are_ambiguous_and_fail_closed(self):
        first = self.store.create_workspace(self.owner.user_id, "First")
        second = self.store.create_workspace(self.other.user_id, "Second")
        self.store.add_member(self.owner.user_id, first, self.member.user_id)
        self.store.add_member(self.other.user_id, second, self.member.user_id)
        self.assertIsNone(
            self.store.resolve_unique_workspace_for_user(self.member.user_id)
        )

    def test_disabled_workspace_no_longer_resolves(self):
        workspace_id = self.store.create_workspace(self.owner.user_id, "Yuki Team")
        self.assertTrue(self.store.disable_workspace(self.owner.user_id, workspace_id))
        self.assertIsNone(
            self.store.resolve_unique_workspace_for_user(self.owner.user_id)
        )

    def test_authorization_callback_failure_denies_mutation(self):
        self.allowed = False
        with self.assertRaises(WorkspaceMembershipDenied):
            self.store.create_workspace(self.owner.user_id, "Denied")
        self.allowed = True
        workspace_id = self.store.create_workspace(self.owner.user_id, "Allowed")
        self.allowed = False
        with self.assertRaises(WorkspaceMembershipDenied):
            self.store.add_member(
                self.owner.user_id, workspace_id, self.member.user_id
            )

    def test_ownership_transfer_is_atomic_and_audited(self):
        workspace_id = self.store.create_workspace(self.owner.user_id, "Yuki Team")
        self.store.add_member(self.owner.user_id, workspace_id, self.member.user_id, "admin")
        self.store.transfer_ownership(self.owner.user_id, workspace_id, self.member.user_id)
        with sqlite3.connect(self.auth.database_path) as db:
            roles = dict(db.execute(
                "SELECT user_id,membership_role FROM workspace_memberships WHERE workspace_id=? AND status='active'",
                (workspace_id,),
            ).fetchall())
        self.assertEqual(roles[self.owner.user_id], "admin")
        self.assertEqual(roles[self.member.user_id], "owner")
        events = self.store.list_audit_events(self.owner.user_id, workspace_id)
        self.assertIn("workspace.ownership_transferred", {event["action"] for event in events})
        with self.assertRaises(WorkspaceMembershipDenied):
            self.store.transfer_ownership(self.owner.user_id, workspace_id, self.other.user_id)

    def test_ownership_transfer_rejects_nonmember_and_same_owner(self):
        workspace_id = self.store.create_workspace(self.owner.user_id, "Yuki Team")
        with self.assertRaises(WorkspaceMembershipConflict):
            self.store.transfer_ownership(self.owner.user_id, workspace_id, self.other.user_id)
        with self.assertRaises(WorkspaceMembershipConflict):
            self.store.transfer_ownership(self.owner.user_id, workspace_id, self.owner.user_id)

    def test_last_active_owner_cannot_be_revoked(self):
        workspace_id = self.store.create_workspace(self.owner.user_id, "Yuki Team")
        with self.assertRaises(WorkspaceMembershipConflict):
            self.store.revoke_member(self.owner.user_id, workspace_id, self.owner.user_id)

    def test_audit_records_are_persisted_and_immutable(self):
        workspace_id = self.store.create_workspace(self.owner.user_id, "Audited")
        self.store.add_member(self.owner.user_id, workspace_id, self.member.user_id)
        events = self.store.list_audit_events(self.owner.user_id, workspace_id)
        self.assertEqual(
            {event["action"] for event in events},
            {"workspace.created", "membership.granted"},
        )
        with sqlite3.connect(self.auth.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "DELETE FROM workspace_membership_audit WHERE workspace_id=?",
                    (workspace_id,),
                )

    def test_exactly_one_active_membership_is_required(self):
        self.assertIsNone(
            self.store.resolve_unique_workspace_for_user(self.member.user_id)
        )
        workspace_id = self.store.create_workspace(self.owner.user_id, "Yuki Team")
        self.store.add_member(self.owner.user_id, workspace_id, self.member.user_id)
        self.assertEqual(
            self.store.resolve_unique_workspace_for_user(self.member.user_id),
            workspace_id,
        )


if __name__ == "__main__":
    unittest.main()
