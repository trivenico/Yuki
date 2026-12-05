import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path

from automation.workflow_approval import WorkflowApprovalService
from automation.workflow_store import WorkflowRunStore
from core.auth import AuthenticationError, BuiltInAuthService, SingleOwnerAuthService, workflow_principal_resolver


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

    def test_login_rate_limit_is_persistent_case_insensitive_and_resets(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            for _ in range(3):
                self.assertTrue(auth.allow_login_attempt("Owner", max_attempts=3, window_seconds=60, now_epoch=1000))
            self.assertFalse(auth.allow_login_attempt("owner", max_attempts=3, window_seconds=60, now_epoch=1001))
            reopened = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            self.assertFalse(reopened.allow_login_attempt("OWNER", max_attempts=3, window_seconds=60, now_epoch=1002))
            self.assertTrue(reopened.allow_login_attempt("owner", max_attempts=3, window_seconds=60, now_epoch=1060))

    def test_login_rate_limit_rejects_invalid_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaises(ValueError):
                auth.allow_login_attempt("owner", max_attempts=0)
            with self.assertRaises(ValueError):
                auth.allow_login_attempt("owner", window_seconds=0)

    def test_first_admin_bootstrap_is_one_time_and_signup_is_least_privilege(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        self.assertIn("users:manage", admin.permissions)
        with self.assertRaises(PermissionError):
            self.auth.bootstrap_admin("other.admin", "Correct horse battery staple 9!")
        user = self.auth.create_account("normal.user", "Another secure password 4!")
        self.assertEqual(user.role, "user")
        self.assertNotIn("workflow:approve", user.permissions)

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

    def test_workflow_approval_uses_authenticated_identity_not_request_claims(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        session = self.auth.authenticate("root.user", "Correct horse battery staple 9!")
        store = WorkflowRunStore(str(Path(self.tmp.name) / "workflow.sqlite3"))
        run = store.create(
            idempotency_key="auth-bound-approval",
            workflow_name="release",
            definition=[{"name": "publish", "action": "emit", "argument": "release", "requires_approval": True}],
        )
        service = WorkflowApprovalService(store, principal_resolver=workflow_principal_resolver(self.auth))
        approved = service.approve(run.run_id, request_context=session.token, expected_version=run.version)
        self.assertEqual(approved.approved_by, admin.user_id)
        with self.assertRaises(AuthenticationError):
            service.approve(run.run_id, request_context="forged-user-token", expected_version=approved.version)


class SingleOwnerAuthServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = str(Path(self.tmp.name) / "owner.sqlite3")

    def test_bootstrap_creates_one_owner_and_disables_public_signup(self):
        auth = SingleOwnerAuthService(self.database, password_iterations=100_000)
        owner = auth.bootstrap_owner("primary.owner", "A sufficiently long owner password 9!")
        self.assertEqual(owner.role, "admin")
        session = auth.authenticate("primary.owner", "A sufficiently long owner password 9!")
        self.assertEqual(auth.resolve_session(session.token).user_id, owner.user_id)
        with self.assertRaisesRegex(PermissionError, "public_account_creation_disabled_single_owner"):
            auth.create_account("second.user", "Another sufficiently long password 8!")
        with self.assertRaises(PermissionError):
            auth.bootstrap_owner("second.owner", "Another sufficiently long password 8!")
        self.assertEqual([user.user_id for user in auth.list_users()], [owner.user_id])

    def test_existing_multi_user_database_requires_explicit_migration(self):
        legacy = BuiltInAuthService(self.database, password_iterations=100_000)
        legacy.bootstrap_admin("first.owner", "A sufficiently long owner password 9!")
        legacy.create_account("legacy.user", "Another sufficiently long password 8!")
        with self.assertRaisesRegex(RuntimeError, "single_owner_auth_requires_explicit_multi_user_migration"):
            SingleOwnerAuthService(self.database, password_iterations=100_000)

    def test_owner_cannot_be_disabled_and_owner_session_remains_valid(self):
        auth = SingleOwnerAuthService(self.database, password_iterations=100_000)
        owner = auth.bootstrap_owner("primary.owner", "A sufficiently long owner password 9!")
        session = auth.authenticate("primary.owner", "A sufficiently long owner password 9!")
        with self.assertRaisesRegex(PermissionError, "single_owner_cannot_disable_owner"):
            auth.disable_user(owner.user_id)
        self.assertEqual(auth.resolve_session(session.token).user_id, owner.user_id)

    def test_single_owner_service_cannot_disable_unknown_accounts(self):
        auth = SingleOwnerAuthService(self.database, password_iterations=100_000)
        self.assertFalse(auth.disable_user("not-the-owner"))



if __name__ == "__main__":
    unittest.main()
