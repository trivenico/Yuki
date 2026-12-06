import tempfile
import unittest
from pathlib import Path

from automation.authenticated_user_recovery_owner_resolver import (
    AuthenticatedRecoveryPrincipal,
    AuthenticatedUserRecoveryOwnerResolver,
)
from core.auth import BuiltInAuthService


class AuthenticatedUserRecoveryOwnerResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.auth = BuiltInAuthService(
            str(Path(self.temp.name) / "auth.sqlite"),
            password_iterations=100_000,
        )
        self.user = self.auth.bootstrap_admin(
            "recovery-admin", "correct horse battery staple",
        )
        self.session = self.auth.authenticate(
            "recovery-admin", "correct horse battery staple",
        )
        self.principal = AuthenticatedRecoveryPrincipal(
            user=self.user, session_token=self.session.token,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_revalidates_session_and_maps_authoritative_owner(self):
        calls = []
        resolver = AuthenticatedUserRecoveryOwnerResolver(
            auth_service=self.auth,
            owner_for_user=lambda user_id: calls.append(user_id) or "tenant-a",
        )
        self.assertEqual(resolver(self.principal), "tenant-a")
        self.assertEqual(calls, [self.user.user_id])

    def test_revoked_session_is_rejected_before_owner_mapping(self):
        calls = []
        resolver = AuthenticatedUserRecoveryOwnerResolver(
            auth_service=self.auth,
            owner_for_user=lambda user_id: calls.append(user_id) or "tenant-a",
        )
        self.assertTrue(self.auth.revoke_session(self.session.token))
        self.assertIsNone(resolver(self.principal))
        self.assertEqual(calls, [])

    def test_disabled_account_session_is_rejected_before_owner_mapping(self):
        calls = []
        resolver = AuthenticatedUserRecoveryOwnerResolver(
            auth_service=self.auth,
            owner_for_user=lambda user_id: calls.append(user_id) or "tenant-a",
        )
        self.assertTrue(self.auth.disable_user(self.user.user_id))
        self.assertIsNone(resolver(self.principal))
        self.assertEqual(calls, [])

    def test_principal_user_must_match_current_session_user(self):
        other = self.auth.create_account(
            "other-user", "another secure password",
        )
        forged = AuthenticatedRecoveryPrincipal(
            user=other, session_token=self.session.token,
        )
        resolver = AuthenticatedUserRecoveryOwnerResolver(
            auth_service=self.auth, owner_for_user=lambda user_id: "tenant-a",
        )
        self.assertIsNone(resolver(forged))

    def test_user_role_is_not_authorized_for_recovery(self):
        regular = self.auth.create_account(
            "regular-user", "another secure password",
        )
        issued = self.auth.authenticate(
            "regular-user", "another secure password",
        )
        principal = AuthenticatedRecoveryPrincipal(
            user=regular, session_token=issued.token,
        )
        calls = []
        resolver = AuthenticatedUserRecoveryOwnerResolver(
            auth_service=self.auth,
            owner_for_user=lambda user_id: calls.append(user_id) or "tenant-a",
        )
        self.assertIsNone(resolver(principal))
        self.assertEqual(calls, [])

    def test_malformed_owner_mapping_fails_closed(self):
        for owner in ("", " tenant-a", "tenant-a ", "tenant-a\n", None, 42):
            with self.subTest(owner=owner):
                resolver = AuthenticatedUserRecoveryOwnerResolver(
                    auth_service=self.auth,
                    owner_for_user=lambda user_id, value=owner: value,
                )
                self.assertIsNone(resolver(self.principal))

    def test_mapping_exception_fails_closed(self):
        def fail(user_id):
            raise RuntimeError("private mapping failure")
        resolver = AuthenticatedUserRecoveryOwnerResolver(
            auth_service=self.auth, owner_for_user=fail,
        )
        self.assertIsNone(resolver(self.principal))


if __name__ == "__main__":
    unittest.main()
