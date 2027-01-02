import hashlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path

from automation.workflow_approval import WorkflowApprovalService
from automation.workflow_store import WorkflowRunStore
from core.auth import AuthenticationError, BuiltInAuthService, task_permission_authorizer, workflow_principal_resolver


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

    def test_first_admin_bootstrap_is_one_time_and_signup_is_least_privilege(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        self.assertIn("users:manage", admin.permissions)
        with self.assertRaises(PermissionError):
            self.auth.bootstrap_admin("other.admin", "Correct horse battery staple 9!")
        user = self.auth.create_account("normal.user", "Another secure password 4!")
        self.assertEqual(user.role, "user")
        self.assertNotIn("workflow:approve", user.permissions)
        self.assertNotIn("task:approve", user.permissions)
        self.assertIn("task:create", user.permissions)
        self.assertIn("task:list", user.permissions)
        self.assertIn("task:read", user.permissions)

    def test_task_runtime_authorizer_is_authenticated_and_owner_scoped(self):
        admin = self.auth.bootstrap_admin("approval.admin", "A sufficiently long admin password 7!")
        user = self.auth.create_account("normal.user", "Another secure password 4!")
        authorize = self.auth.task_runtime_authorizer()

        self.assertTrue(authorize(admin.user_id, "task:approve", "task-123"))
        self.assertTrue(authorize(admin.user_id, "task:cancel", "task-123"))
        self.assertFalse(authorize(user.user_id, "task:approve", "task-123"))
        self.assertFalse(authorize(user.user_id, "task:cancel", "task-123"))
        self.assertTrue(authorize(user.user_id, "task:create", ""))
        self.assertTrue(authorize(user.user_id, "task:list", ""))
        self.assertTrue(authorize(user.user_id, "task:read", "task-123"))
        self.assertFalse(authorize(user.user_id, "task:approve", "task-123"))
        self.assertFalse(authorize(user.user_id, "task:list", "task-123"))
        self.assertFalse(authorize(user.user_id, "task:read", ""))
        self.assertFalse(authorize(user.user_id, "task:create", "task-123"))
        self.assertFalse(authorize("forged-owner", "task:list", ""))
        self.assertFalse(authorize(user.user_id, "task:read", "bad\x00task"))

        self.assertTrue(self.auth.disable_user(user.user_id))
        self.assertFalse(authorize(user.user_id, "task:list", ""))
        self.assertFalse(authorize(user.user_id, "task:read", "task-123"))
        self.assertFalse(authorize(user.user_id, "task:approve", "task-123"))

    def test_task_runtime_authorizer_rejects_malformed_inputs(self):
        authorize = self.auth.task_runtime_authorizer()
        self.assertFalse(authorize(None, "task:list", ""))
        self.assertFalse(authorize("bad\x00actor", "task:list", ""))
        self.assertFalse(authorize("missing-user", "task:read", "task-1"))
        self.assertFalse(authorize("missing-user", "task:list", ""))

    def test_task_permission_authorizer_binds_actions_to_live_session(self):
        user = self.auth.create_account("session.user", "A sufficiently long password 3!")
        session = self.auth.authenticate("session.user", "A sufficiently long password 3!")
        current_token = [session.token]
        authorize = task_permission_authorizer(
            self.auth, session_token_provider=lambda: current_token[0],
        )

        self.assertTrue(authorize(user.user_id, "task:create", ""))
        self.assertTrue(authorize(user.user_id, "task:list", ""))
        self.assertTrue(authorize(user.user_id, "task:read", "task-1"))
        self.assertFalse(authorize("forged-owner", "task:read", "task-1"))
        self.assertFalse(authorize(user.user_id, "task:approve", "task-1"))
        self.assertFalse(authorize(user.user_id, "task:cancel", "task-1"))
        self.assertFalse(authorize(user.user_id, "task:list", "task-1"))
        self.assertFalse(authorize(user.user_id, "task:create", "task-1"))
        self.assertFalse(authorize(user.user_id, "task:read", "bad\x00task"))
        self.assertFalse(authorize("bad\x00actor", "task:list", ""))
        self.assertFalse(authorize(user.user_id, "agent:read", ""))
        self.assertFalse(authorize(user.user_id, "task:recover", ""))
        self.assertFalse(authorize(user.user_id, "task:lease:renew", "task-1"))

        current_token[0] = "invalid-session-token"
        self.assertFalse(authorize(user.user_id, "task:list", ""))
        current_token[0] = session.token
        self.assertTrue(self.auth.revoke_session(session.token))
        self.assertFalse(authorize(user.user_id, "task:list", ""))

    def test_task_permission_authorizer_fails_closed_on_provider_errors(self):
        user = self.auth.create_account("provider.user", "Another secure password 4!")
        authorize = task_permission_authorizer(
            self.auth,
            session_token_provider=lambda: (_ for _ in ()).throw(RuntimeError("session unavailable")),
        )
        self.assertFalse(authorize(user.user_id, "task:list", ""))
        with self.assertRaises(TypeError):
            task_permission_authorizer(self.auth, session_token_provider=None)

    def test_specialist_permissions_are_role_scoped(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        self.assertIn("agents:read", admin.permissions)
        self.assertIn("agents:manage", admin.permissions)
        self.assertIn("workers:read", admin.permissions)
        self.assertIn("workers:manage", admin.permissions)

        self.auth.create_account("operator.user", "Another secure password 4!")
        with self.auth._connect() as db:
            db.execute(
                "UPDATE auth_users SET role='operator' WHERE username=?",
                ("operator.user",),
            )
        operator_session = self.auth.authenticate(
            "operator.user", "Another secure password 4!"
        )
        operator = self.auth.resolve_session(operator_session.token)
        self.assertIn("agents:read", operator.permissions)
        self.assertNotIn("agents:manage", operator.permissions)
        self.assertIn("workers:read", operator.permissions)
        self.assertNotIn("workers:manage", operator.permissions)
        self.assertIn("task:list", operator.permissions)
        self.assertIn("task:read", operator.permissions)

        self.auth.create_account("normal.user", "A third secure password 5!")
        user_session = self.auth.authenticate(
            "normal.user", "A third secure password 5!"
        )
        user = self.auth.resolve_session(user_session.token)
        self.assertNotIn("agents:read", user.permissions)
        self.assertNotIn("agents:manage", user.permissions)
        self.assertNotIn("workers:read", user.permissions)
        self.assertNotIn("workers:manage", user.permissions)

    def test_session_hash_liveness_rejects_revoked_expired_and_disabled_sessions(self):
        user = self.auth.create_account(
            "approval.liveness", "A sufficiently long password 8!",
        )
        active = self.auth.authenticate(
            "approval.liveness", "A sufficiently long password 8!",
        )
        active_hash = hashlib.sha256(active.token.encode("utf-8")).hexdigest()
        self.assertTrue(self.auth.is_session_hash_active(active_hash))
        self.assertFalse(self.auth.is_session_hash_active("not-a-digest"))

        self.assertTrue(self.auth.revoke_session(active.token))
        self.assertFalse(self.auth.is_session_hash_active(active_hash))

        expiring = self.auth.authenticate(
            "approval.liveness", "A sufficiently long password 8!",
        )
        expiring_hash = hashlib.sha256(expiring.token.encode("utf-8")).hexdigest()
        with self.auth._connect() as db:
            db.execute(
                "UPDATE auth_sessions SET expires_at=? WHERE token_hash=?",
                ("2000-01-01T00:00:00+00:00", expiring_hash),
            )
        self.assertFalse(self.auth.is_session_hash_active(expiring_hash))

        disabled_session = self.auth.authenticate(
            "approval.liveness", "A sufficiently long password 8!",
        )
        disabled_hash = hashlib.sha256(
            disabled_session.token.encode("utf-8")
        ).hexdigest()
        self.assertTrue(self.auth.disable_user(user.user_id))
        self.assertFalse(self.auth.is_session_hash_active(disabled_hash))

    def test_task_execution_authorization_is_owner_bound_and_serialized_with_revocation(self):
        user = self.auth.create_account(
            "execution.owner", "A sufficiently long password 9!",
        )
        session = self.auth.authenticate(
            "execution.owner", "A sufficiently long password 9!",
        )
        digest = hashlib.sha256(session.token.encode("utf-8")).hexdigest()
        approval_digest = hashlib.sha256(b"approved request").hexdigest()
        context = {
            "session_hash": digest,
            "owner_id": user.user_id,
            "task_id": "task-execution-1",
            "approval_digest": approval_digest,
        }
        self.assertTrue(self.auth.authorize_task_execution(**context))
        wrong_owner = dict(context, owner_id="different-owner")
        self.assertFalse(self.auth.authorize_task_execution(**wrong_owner))
        self.assertTrue(self.auth.revoke_session(session.token))
        self.assertFalse(self.auth.authorize_task_execution(**context))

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

    def test_session_revocation_outbox_dispatches_only_hash_and_acknowledges_success(self):
        self.auth.create_account("outbox.user", "A sufficiently long password 3!")
        session = self.auth.authenticate("outbox.user", "A sufficiently long password 3!")
        observed = []
        self.auth.set_session_revocation_handler(observed.append)

        self.assertTrue(self.auth.revoke_session(session.token))
        expected_hash = hashlib.sha256(session.token.encode("utf-8")).hexdigest()
        self.assertEqual(observed, [expected_hash])
        self.assertEqual(self.auth.pending_session_revocations(), [])
        self.assertFalse(self.auth.revoke_session(session.token))

    def test_session_revocation_outbox_retries_after_handler_failure(self):
        self.auth.create_account("retry.user", "A sufficiently long password 3!")
        session = self.auth.authenticate("retry.user", "A sufficiently long password 3!")
        self.auth.set_session_revocation_handler(
            lambda _digest: (_ for _ in ()).throw(RuntimeError("temporary task store failure"))
        )

        self.assertTrue(self.auth.revoke_session(session.token))
        digest = hashlib.sha256(session.token.encode("utf-8")).hexdigest()
        self.assertEqual(self.auth.pending_session_revocations(), [digest])

        delivered = []
        self.auth.set_session_revocation_handler(delivered.append)
        result = self.auth.dispatch_pending_session_revocations()
        self.assertEqual(delivered, [digest])
        self.assertEqual(result, {"processed": 1, "deferred": False})
        self.assertEqual(self.auth.pending_session_revocations(), [])

    def test_disabling_user_enqueues_every_active_session_for_revocation(self):
        user = self.auth.create_account("disable.outbox", "A sufficiently long password 3!")
        first = self.auth.authenticate("disable.outbox", "A sufficiently long password 3!")
        second = self.auth.authenticate("disable.outbox", "A sufficiently long password 3!")
        delivered = []
        self.auth.set_session_revocation_handler(delivered.append)

        self.assertTrue(self.auth.disable_user(user.user_id))
        expected = {
            hashlib.sha256(first.token.encode("utf-8")).hexdigest(),
            hashlib.sha256(second.token.encode("utf-8")).hexdigest(),
        }
        self.assertEqual(set(delivered), expected)
        self.assertEqual(self.auth.pending_session_revocations(), [])
        self.assertIsNone(self.auth.resolve_session(first.token))
        self.assertIsNone(self.auth.resolve_session(second.token))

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


    def test_active_account_enumeration_excludes_disabled_users(self):
        active = self.auth.create_account("active.user", "A sufficiently long password 3!")
        disabled = self.auth.create_account("disabled.user", "Another secure password 4!")
        self.assertTrue(self.auth.is_active_user(active.user_id))
        self.assertIn(disabled.user_id, {user.user_id for user in self.auth.list_users()})
        self.assertIn(disabled.user_id, {user.user_id for user in self.auth.list_active_users()})
        self.assertTrue(self.auth.disable_user(disabled.user_id))
        self.assertFalse(self.auth.is_active_user(disabled.user_id))
        self.assertEqual(
            {user.user_id for user in self.auth.list_active_users()},
            {active.user_id},
        )
        self.assertEqual(
            {user.user_id for user in self.auth.list_users()},
            {active.user_id, disabled.user_id},
        )
        self.assertFalse(self.auth.is_active_user("missing-account"))
        self.assertFalse(self.auth.is_active_user("bad\x00identifier"))
\n
    def test_disabled_account_performs_password_hash_work_before_failure(self):
        user = self.auth.create_account(
            "disabled.timing", "A sufficiently long password 3!",
        )
        self.assertTrue(self.auth.disable_user(user.user_id))
        with patch("core.auth.hashlib.pbkdf2_hmac", wraps=hashlib.pbkdf2_hmac) as derive:
            with self.assertRaises(AuthenticationError):
                self.auth.authenticate("disabled.timing", "wrong password")
        self.assertEqual(derive.call_count, 1)

    def test_locked_account_performs_password_hash_work_before_failure(self):
        self.auth.create_account(
            "locked.timing", "A sufficiently long password 3!",
        )
        for _ in range(self.auth.max_failed_logins):
            with self.assertRaises(AuthenticationError):
                self.auth.authenticate("locked.timing", "wrong password")
        with patch("core.auth.hashlib.pbkdf2_hmac", wraps=hashlib.pbkdf2_hmac) as derive:
            with self.assertRaises(AuthenticationError):
                self.auth.authenticate("locked.timing", "wrong password")
        self.assertEqual(derive.call_count, 1)


if __name__ == "__main__":
    unittest.main()
