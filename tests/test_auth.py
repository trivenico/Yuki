import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path

from automation.workflow_approval import WorkflowApprovalService
from automation.workflow_store import WorkflowRunStore
from core.auth import (
    AuthenticationError,
    BuiltInAuthService,
    task_permission_authorizer,
    workflow_principal_resolver,
)


class BuiltInAuthServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.auth = BuiltInAuthService(
            str(Path(self.tmp.name) / "auth.sqlite3"),
            password_iterations=100_000,
            session_ttl_seconds=3600,
            max_failed_logins=3,
            lockout_seconds=30,
        )

    def test_active_owner_enumeration_is_bounded_and_excludes_disabled_accounts(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        alice = self.auth.create_account("alice.user", "A sufficiently long password 3!")
        bob = self.auth.create_account("bob.user", "A sufficiently long password 4!")
        self.assertTrue(self.auth.disable_user(bob.user_id))
        self.assertEqual(
            self.auth.list_active_user_ids(limit=1),
            tuple(sorted((admin.user_id, alice.user_id))[:1]),
        )
        first = self.auth.list_active_user_ids(limit=1)
        second = self.auth.list_active_user_ids(after_user_id=first[-1], limit=10)
        self.assertEqual(set(first + second), {admin.user_id, alice.user_id})
        self.assertNotIn(bob.user_id, first + second)
        with self.assertRaises(ValueError):
            self.auth.list_active_user_ids(limit=0)
        with self.assertRaises(ValueError):
            self.auth.list_active_user_ids(after_user_id="bad\x00cursor")

    def test_single_owner_mode_blocks_every_additional_account_atomically(self):
        single = BuiltInAuthService(
            str(Path(self.tmp.name) / "single-owner.sqlite3"),
            password_iterations=100_000, single_owner_mode=True,
        )
        with self.assertRaisesRegex(PermissionError, "administrator bootstrap only"):
            single.create_account("premature.user", "A private secure password 8!")
        owner = single.bootstrap_admin("private.owner", "A private secure password 9!")
        self.assertEqual(single.assert_single_owner(), 1)
        with self.assertRaisesRegex(PermissionError, "Single-owner mode"):
            single.create_account("second.user", "Another secure password 9!")
        self.assertEqual(single.list_active_user_ids(), (owner.user_id,))
        self.assertEqual(single.assert_single_owner(), 1)

    def test_single_owner_mode_rejects_legacy_multi_account_workspace(self):
        path = str(Path(self.tmp.name) / "legacy.sqlite3")
        legacy = BuiltInAuthService(path, password_iterations=100_000)
        legacy.bootstrap_admin("private.owner", "A private secure password 9!")
        legacy.create_account("legacy.user", "Another secure password 9!")
        private = BuiltInAuthService(path, password_iterations=100_000, single_owner_mode=True)
        with self.assertRaisesRegex(RuntimeError, "single_owner_workspace_contains_multiple_accounts"):
            private.assert_single_owner()
        with self.assertRaisesRegex(PermissionError, "Single-owner mode"):
            private.create_account("third.user", "Third secure password 9!")

    def test_first_admin_bootstrap_is_one_time_and_signup_is_least_privilege(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        self.assertIn("users:manage", admin.permissions)
        self.assertIn("agents:read", admin.permissions)
        self.assertIn("agents:manage", admin.permissions)
        with self.assertRaises(PermissionError):
            self.auth.bootstrap_admin("other.admin", "Correct horse battery staple 9!")
        user = self.auth.create_account("normal.user", "Another secure password 4!")
        self.assertEqual(user.role, "user")
        self.assertNotIn("workflow:approve", user.permissions)
        self.assertNotIn("agents:read", user.permissions)
        self.assertNotIn("agents:manage", user.permissions)

    def test_login_stores_only_session_hash_and_logout_revokes(self):
        self.auth.create_account("alice.user", "A sufficiently long password 3!")
        session = self.auth.authenticate("ALICE.USER", "A sufficiently long password 3!")
        self.assertTrue(session.token)
        self.assertEqual(self.auth.resolve_session(session.token).username, "alice.user")
        with self.auth._connect() as db:
            row = db.execute("SELECT token_hash FROM auth_sessions").fetchone()
            self.assertNotEqual(row["token_hash"], session.token)
        self.assertTrue(self.auth.revoke_session(session.token))
        self.assertIsNone(self.auth.resolve_session(session.token))
        self.assertFalse(self.auth.revoke_session(session.token))

    def test_invalid_credentials_are_generic_and_lock_account(self):
        self.auth.create_account("alice.user", "A sufficiently long password 3!")
        for _ in range(3):
            with self.assertRaises(AuthenticationError):
                self.auth.authenticate("alice.user", "wrong password")
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate("alice.user", "A sufficiently long password 3!")

    def test_unknown_disabled_and_locked_accounts_all_run_password_hash(self):
        self.auth.create_account("disabled.user", "A sufficiently long password 3!")
        self.auth.create_account("locked.user", "A sufficiently long password 4!")
        disabled = next(u for u in self.auth.list_users() if u.username == "disabled.user")
        self.auth.disable_user(disabled.user_id)
        for _ in range(self.auth.max_failed_logins):
            with self.assertRaises(AuthenticationError):
                self.auth.authenticate("locked.user", "wrong password")

        real_hash = __import__("hashlib").pbkdf2_hmac
        for username in ("missing.user", "disabled.user", "locked.user"):
            with patch("core.auth.hashlib.pbkdf2_hmac", wraps=real_hash) as hashed:
                with self.assertRaises(AuthenticationError):
                    self.auth.authenticate(username, "A sufficiently long password 9!")
                self.assertEqual(hashed.call_count, 1, username)

    def test_lockout_expiry_starts_a_fresh_failed_login_window(self):
        self.auth.create_account("alice.user", "A sufficiently long password 3!")
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with patch(
            "core.auth._utcnow",
            side_effect=[
                start,
                start,
                start,
                start + timedelta(seconds=self.auth.lockout_seconds + 1),
            ],
        ):
            for _ in range(self.auth.max_failed_logins):
                with self.assertRaises(AuthenticationError):
                    self.auth.authenticate("alice.user", "wrong password")
            with self.assertRaises(AuthenticationError):
                self.auth.authenticate("alice.user", "wrong password")

        with self.auth._connect() as db:
            row = db.execute(
                "SELECT failed_logins, locked_until FROM auth_users WHERE username=?",
                ("alice.user",),
            ).fetchone()
        self.assertEqual(row["failed_logins"], 1)
        self.assertIsNone(row["locked_until"])

    def test_authorization_version_advances_when_role_or_disabled_state_changes(self):
        user = self.auth.create_account("version.user", "A sufficiently long password 5!")
        self.assertEqual(user.authorization_version, 1)
        session = self.auth.authenticate("version.user", "A sufficiently long password 5!")
        with self.auth._connect() as db:
            db.execute("UPDATE auth_users SET role='operator' WHERE user_id=?", (user.user_id,))
        refreshed = self.auth.resolve_session(session.token)
        self.assertEqual(refreshed.role, "operator")
        self.assertEqual(refreshed.authorization_version, 2)
        listed = next(item for item in self.auth.list_users() if item.user_id == user.user_id)
        self.assertEqual(listed.authorization_version, 2)
        self.assertTrue(self.auth.disable_user(user.user_id))
        with self.auth._connect() as db:
            version = db.execute(
                "SELECT authorization_version FROM auth_users WHERE user_id=?", (user.user_id,)
            ).fetchone()["authorization_version"]
        self.assertEqual(version, 3)
        self.assertIsNone(self.auth.resolve_session(session.token))

    def test_disabled_account_sessions_are_rejected(self):
        user = self.auth.create_account("alice.user", "A sufficiently long password 3!")
        session = self.auth.authenticate("alice.user", "A sufficiently long password 3!")
        self.assertTrue(self.auth.disable_user(user.user_id))
        self.assertIsNone(self.auth.resolve_session(session.token))

    def test_password_and_configuration_validation(self):
        with self.assertRaises(ValueError):
            self.auth.create_account("ab", "too short")
        with self.assertRaises(ValueError):
            BuiltInAuthService(str(Path(self.tmp.name) / "bad.sqlite3"), password_iterations=1)

    def test_task_permission_authorizer_binds_actor_permissions_and_live_session(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        session = self.auth.authenticate("root.user", "Correct horse battery staple 9!")
        authorize = task_permission_authorizer(
            self.auth, session_token_provider=lambda: session.token,
        )
        self.assertTrue(authorize(admin.user_id, "task:create", ""))
        self.assertTrue(authorize(admin.user_id, "task:approve", "task-1"))
        self.assertTrue(authorize(admin.user_id, "agent:plan", ""))
        self.assertTrue(authorize(admin.user_id, "agent:dispatch", "plan-1"))
        self.assertTrue(authorize(admin.user_id, "agent:manage", "agent-1"))
        self.assertFalse(authorize("forged-actor", "task:create", ""))
        self.assertFalse(authorize(admin.user_id, "task:complete", "task-1"))
        self.auth.revoke_session(session.token)
        self.assertFalse(authorize(admin.user_id, "task:create", ""))

    def test_task_permission_authorizer_keeps_basic_users_read_only(self):
        user = self.auth.create_account("basic.user", "A sufficiently long password 3!")
        session = self.auth.authenticate("basic.user", "A sufficiently long password 3!")
        authorize = task_permission_authorizer(
            self.auth, session_token_provider=lambda: session.token,
        )
        self.assertTrue(authorize(user.user_id, "task:list", ""))
        self.assertFalse(authorize(user.user_id, "task:approve", "task-1"))
        self.assertFalse(authorize(user.user_id, "agent:read", ""))
        self.assertFalse(authorize(user.user_id, "agent:dispatch", "plan-1"))
    def test_workflow_approval_uses_authenticated_identity_not_request_claims(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        session = self.auth.authenticate("root.user", "Correct horse battery staple 9!")
        store = WorkflowRunStore(str(Path(self.tmp.name) / "workflow.sqlite3"))
        run = store.create(
            idempotency_key="auth-bound-approval",
            workflow_name="release",
            definition=[{"name": "publish", "action": "emit", "argument": "release", "requires_approval": True}],
            owner_hash=store.owner_digest(admin.user_id),
        )
        service = WorkflowApprovalService(store, principal_resolver=workflow_principal_resolver(self.auth))
        approved = service.approve(run.run_id, request_context=session.token, expected_version=run.version)
        self.assertEqual(approved.approved_by, admin.user_id)
        with self.assertRaises(AuthenticationError):
            service.approve(run.run_id, request_context="forged-user-token", expected_version=approved.version)


    def test_login_rate_limit_is_durable_shared_and_tracks_username_and_ip(self):
        other = BuiltInAuthService(str(Path(self.tmp.name) / "auth.sqlite3"), password_iterations=100_000, session_ttl_seconds=3600, max_failed_logins=3, lockout_seconds=30)
        self.assertEqual(self.auth.consume_login_rate_limit("Alice", "192.0.2.1", limit=2, window_seconds=60), 0)
        self.assertEqual(other.consume_login_rate_limit("ALICE", "192.0.2.1", limit=2, window_seconds=60), 0)
        self.assertGreater(self.auth.consume_login_rate_limit("alice", "192.0.2.1", limit=2, window_seconds=60), 0)
        self.assertGreater(other.consume_login_rate_limit("another.user", "192.0.2.1", limit=2, window_seconds=60), 0)

    def test_login_rate_limit_rejects_invalid_policy(self):
        with self.assertRaises(ValueError):
            self.auth.consume_login_rate_limit("alice", "192.0.2.1", limit=0)
        with self.assertRaises(ValueError):
            self.auth.consume_login_rate_limit("alice", "192.0.2.1", window_seconds=0)
    def test_expired_lockout_starts_a_fresh_failed_login_window(self):
        self.auth.create_account("alice.user", "A sufficiently long password 3!")
        for _ in range(3):
            with self.assertRaises(AuthenticationError):
                self.auth.authenticate("alice.user", "wrong password")
        with self.auth._connect() as db:
            db.execute("UPDATE auth_users SET locked_until=? WHERE username=?",
                       ("2000-01-01T00:00:00+00:00", "alice.user"))
        with self.assertRaises(AuthenticationError):
            self.auth.authenticate("alice.user", "wrong password")
        with self.auth._connect() as db:
            row = db.execute("SELECT failed_logins, locked_until FROM auth_users WHERE username=?",
                             ("alice.user",)).fetchone()
        self.assertEqual(row["failed_logins"], 1)
        self.assertIsNone(row["locked_until"])
        session = self.auth.authenticate("alice.user", "A sufficiently long password 3!")
        self.assertEqual(self.auth.resolve_session(session.token).username, "alice.user")

    def test_expired_lockout_counter_can_reach_threshold_again(self):
        self.auth.create_account("alice.user", "A sufficiently long password 3!")
        with self.auth._connect() as db:
            db.execute("UPDATE auth_users SET failed_logins=?, locked_until=? WHERE username=?",
                       (3, "2000-01-01T00:00:00+00:00", "alice.user"))
        for _ in range(3):
            with self.assertRaises(AuthenticationError):
                self.auth.authenticate("alice.user", "wrong password")
        with self.auth._connect() as db:
            row = db.execute("SELECT failed_logins, locked_until FROM auth_users WHERE username=?",
                             ("alice.user",)).fetchone()
        self.assertEqual(row["failed_logins"], 3)
        self.assertIsNotNone(row["locked_until"])
if __name__ == "__main__":
    unittest.main()
