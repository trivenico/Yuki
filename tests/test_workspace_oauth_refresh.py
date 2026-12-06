import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.oauth_credential_vault import SQLiteOAuthCredentialVault
from core.workspace_oauth_credentials import WorkspaceOAuthCredentialService
from core.workspace_oauth_refresh import (
    WorkspaceOAuthRefreshError, WorkspaceOAuthRefreshService,
)


class Cipher:
    def encrypt(self, plaintext, *, associated_data):
        tag = hmac.new(b"c" * 32, associated_data + plaintext, hashlib.sha256).digest()
        return "key", tag + plaintext
    def decrypt(self, key_id, ciphertext, *, associated_data):
        tag, plaintext = ciphertext[:32], ciphertext[32:]
        if key_id != "key" or not hmac.compare_digest(
            tag, hmac.new(b"c" * 32, associated_data + plaintext, hashlib.sha256).digest()
        ):
            raise ValueError("invalid ciphertext")
        return plaintext


class WorkspaceOAuthRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = "ws-" + "r" * 24
        self.actor = SimpleNamespace(user_id="owner")
        self.vault = SQLiteOAuthCredentialVault(
            str(Path(self.temp.name) / "vault.db"), cipher=Cipher(),
            hmac_key=b"h" * 32, clock=lambda: 1000,
        )
        self.credentials = WorkspaceOAuthCredentialService(
            self.vault,
            authorize=lambda actor, action, workspace: (
                getattr(actor, "user_id", None) == "owner"
                and action == "integrations:manage" and workspace == self.workspace
            ),
            consent_check=lambda *_: True,
        )
        self.credentials.store(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
            access_token="old.access", refresh_token="old.refresh",
            expires_at=1001, scopes=["read"],
        )

    def test_refresh_rotates_credentials_atomically_and_preserves_scope_bound(self):
        calls = []
        service = WorkspaceOAuthRefreshService(
            self.credentials,
            exchange=lambda credential: (
                calls.append(credential.version) or {
                    "access_token": "new.access", "refresh_token": "new.refresh",
                    "expires_at": 5000, "scopes": ["read"],
                }
            ),
            verify_identity=lambda token: token == "new.access",
            clock=lambda: 1000,
        )
        result = service.refresh(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertEqual((result.status, result.credential_version), ("refreshed", 2))
        self.assertEqual(calls, [1])
        record = self.credentials.get_for_trusted_execution(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertEqual((record.access_token, record.refresh_token), ("new.access", "new.refresh"))

    def test_ambiguous_provider_failure_quarantines_generation_without_retry(self):
        calls = []
        def exchange(_credential):
            calls.append("called")
            raise TimeoutError("simulated ambiguous provider timeout")
        service = WorkspaceOAuthRefreshService(
            self.credentials, exchange=exchange,
            verify_identity=lambda _: True, clock=lambda: 1000,
        )
        with self.assertRaisesRegex(WorkspaceOAuthRefreshError, "refresh_outcome_uncertain"):
            service.refresh(
                actor=self.actor, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )
        with self.assertRaisesRegex(WorkspaceOAuthRefreshError, "reauthorization_required"):
            service.refresh(
                actor=self.actor, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )
        self.assertEqual(calls, ["called"])

    def test_scope_expansion_and_identity_mismatch_fail_closed(self):
        service = WorkspaceOAuthRefreshService(
            self.credentials,
            exchange=lambda _: {
                "access_token": "other.account", "refresh_token": "rotated.refresh",
                "expires_at": 5000, "scopes": ["read", "write"],
            },
            verify_identity=lambda _: False, clock=lambda: 1000,
        )
        with self.assertRaises(WorkspaceOAuthRefreshError):
            service.refresh(
                actor=self.actor, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )
        current = self.credentials.get_for_trusted_execution(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertNotEqual(current.access_token, "other.account")


    def test_identity_mismatch_quarantines_refresh_generation(self):
        service = WorkspaceOAuthRefreshService(
            self.credentials,
            exchange=lambda _: {
                "access_token": "wrong.identity", "refresh_token": "rotated.refresh",
                "expires_at": 5000, "scopes": ["read"],
            },
            verify_identity=lambda _: False, clock=lambda: 1000,
        )
        with self.assertRaises(WorkspaceOAuthRefreshError):
            service.refresh(
                actor=self.actor, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )
        current = self.credentials.get_for_trusted_execution(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertEqual(current.access_token, "old.access")
        with self.assertRaises(WorkspaceOAuthRefreshError):
            service.refresh(
                actor=self.actor, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )

    def test_not_due_does_not_call_provider(self):
        self.credentials.vault.rotate(
            owner_id="workspace:" + self.workspace, provider_id="provider",
            account_id="account", expected_version=1,
            expected_refresh_token="old.refresh", access_token="new.access",
            refresh_token="new.refresh", expires_at=9000, scopes=["read"],
        )
        service = WorkspaceOAuthRefreshService(
            self.credentials, exchange=lambda _: self.fail("provider must not be called"),
            verify_identity=lambda _: True, clock=lambda: 1000,
        )
        result = service.refresh(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertEqual(result.status, "not_due")


if __name__ == "__main__":
    unittest.main()
