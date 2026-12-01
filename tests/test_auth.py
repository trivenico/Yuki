import hashlib
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path

from automation.workflow_approval import WorkflowApprovalService
from automation.workflow_store import WorkflowRunStore, WorkflowTransitionError
from core.auth import AuthenticationError, BuiltInAuthService, workflow_principal_resolver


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

    def test_revoked_approval_session_cannot_claim_queued_work(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        session = self.auth.authenticate("root.user", "Correct horse battery staple 9!")
        # Auth and workflow tables share one SQLite database so claim can
        # validate the session inside its BEGIN IMMEDIATE transaction.
        store = WorkflowRunStore(
            self.auth.database_path, require_active_approval_sessions=True,
        )
        protected = store.create(
            idempotency_key="revoked-session-protected",
            workflow_name="protected-release",
            definition=[{"name": "publish", "action": "emit", "argument": "release",
                         "requires_approval": True}],
            owner_id=admin.user_id,
        )
        ordinary = store.create(
            idempotency_key="revoked-session-ordinary",
            workflow_name="ordinary-work",
            definition=[{"name": "prepare", "action": "emit", "argument": "draft",
                         "requires_approval": False}],
            owner_id=admin.user_id,
        )
        service = WorkflowApprovalService(
            store, principal_resolver=workflow_principal_resolver(self.auth),
        )
        approved = service.approve(
            protected.run_id, request_context=session.token,
            expected_version=protected.version,
        )
        self.assertEqual(approved.approved_by, admin.user_id)
        self.assertTrue(self.auth.revoke_session(session.token))

        # A stale persisted approval is not eligible, even if asynchronous
        # cancellation has not yet run. Unprotected work remains claimable.
        claimed = store.claim_next(worker_id="worker-after-logout")
        self.assertEqual(claimed.run_id, ordinary.run_id)
        self.assertEqual(store.get(protected.run_id).state, "queued")

    def test_expired_approval_session_cannot_claim_queued_work(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        session = self.auth.authenticate("root.user", "Correct horse battery staple 9!")
        store = WorkflowRunStore(
            self.auth.database_path, require_active_approval_sessions=True,
        )
        run = store.create(
            idempotency_key="expired-approval-session",
            workflow_name="protected-release",
            definition=[{"name": "publish", "action": "emit", "argument": "release",
                         "requires_approval": True}],
            owner_id=admin.user_id,
        )
        service = WorkflowApprovalService(
            store, principal_resolver=workflow_principal_resolver(self.auth),
        )
        service.approve(run.run_id, request_context=session.token, expected_version=run.version)
        with self.auth._connect() as db:
            db.execute(
                "UPDATE auth_sessions SET expires_at=? WHERE token_hash=?",
                ("2000-01-01T00:00:00+00:00",
                 hashlib.sha256(session.token.encode("utf-8")).hexdigest()),
            )
        self.assertIsNone(store.claim_next(worker_id="worker-after-expiry"))
        self.assertEqual(store.get(run.run_id).state, "queued")

    def test_disabled_approver_session_cannot_claim_queued_work(self):
        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        session = self.auth.authenticate("root.user", "Correct horse battery staple 9!")
        store = WorkflowRunStore(
            self.auth.database_path, require_active_approval_sessions=True,
        )
        run = store.create(
            idempotency_key="disabled-approver-session",
            workflow_name="protected-release",
            definition=[{"name": "publish", "action": "emit", "argument": "release",
                         "requires_approval": True}],
            owner_id=admin.user_id,
        )
        service = WorkflowApprovalService(
            store, principal_resolver=workflow_principal_resolver(self.auth),
        )
        service.approve(run.run_id, request_context=session.token, expected_version=run.version)
        self.assertTrue(self.auth.disable_user(admin.user_id))
        self.assertIsNone(store.claim_next(worker_id="worker-after-disable"))
        self.assertEqual(store.get(run.run_id).state, "queued")

    def test_strict_approval_session_mode_fails_closed_without_auth_table(self):
        store = WorkflowRunStore(
            str(Path(self.tmp.name) / "workflow-only.sqlite3"),
            require_active_approval_sessions=True,
        )
        protected = store.create(
            idempotency_key="strict-mode-missing-auth-table",
            workflow_name="protected-release",
            definition=[{"name": "publish", "action": "emit", "argument": "release",
                         "requires_approval": True}],
            owner_id="reviewer",
        )
        # Persisting a syntactically valid approval is insufficient when the
        # configured session authority is absent.
        approved = store.approve(
            protected.run_id, actor_id="reviewer", session_id="reviewer-session",
            expected_version=protected.version,
        )
        with self.assertRaises(WorkflowTransitionError):
            store.claim_next(worker_id="worker")
        self.assertEqual(store.get(approved.run_id).state, "queued")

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
        with self.assertRaisesRegex(PermissionError, "Trusted principal resolution failed closed"):
            service.approve(run.run_id, request_context="forged-user-token", expected_version=approved.version)


    def test_authenticated_task_runtime_factory_enforces_shared_session_authority(self):
        from automation.authenticated_task_runtime import build_authenticated_task_runtime

        admin = self.auth.bootstrap_admin("root.user", "Correct horse battery staple 9!")
        session = self.auth.authenticate("root.user", "Correct horse battery staple 9!")
        runtime = build_authenticated_task_runtime(
            self.auth,
            authorize=lambda actor, action, task_id: True,
        )
        self.assertTrue(runtime.store.require_active_approval_sessions)
        self.assertTrue(
            os.path.samefile(
                runtime.store.database_path, self.auth.database_path,
            )
        )
        run = runtime.store.create(
            idempotency_key="factory-shared-session-authority",
            workflow_name="protected-release",
            definition=[{"name": "publish", "action": "emit", "argument": "release",
                         "requires_approval": True}],
            owner_id=admin.user_id,
        )
        service = WorkflowApprovalService(
            runtime.store,
            principal_resolver=workflow_principal_resolver(self.auth),
        )
        service.approve(
            run.run_id, request_context=session.token, expected_version=run.version,
        )
        self.assertTrue(self.auth.revoke_session(session.token))
        self.assertIsNone(runtime.store.claim_next(worker_id="factory-worker"))
        self.assertEqual(runtime.store.get(run.run_id).state, "queued")


if __name__ == "__main__":
    unittest.main()
