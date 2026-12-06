import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.oauth_credential_vault import SQLiteOAuthCredentialVault
from core.workspace_oauth_registry import WorkspaceOAuthConsentRequired
from core.workspace_oauth_credentials import (
    WorkspaceOAuthCredentialAccessDenied, WorkspaceOAuthCredentialService,
)


class Cipher:
    def encrypt(self, plaintext, *, associated_data):
        tag = hmac.new(b"k" * 32, associated_data + plaintext, hashlib.sha256).digest()
        return "test-key", tag + plaintext

    def decrypt(self, key_id, ciphertext, *, associated_data):
        if key_id != "test-key":
            raise ValueError()
        tag, plaintext = ciphertext[:32], ciphertext[32:]
        expected = hmac.new(b"k" * 32, associated_data + plaintext, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError()
        return plaintext


class WorkspaceOAuthCredentialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        vault = SQLiteOAuthCredentialVault(
            str(Path(self.temp.name) / "vault.sqlite3"),
            cipher=Cipher(), hmac_key=b"h" * 32, clock=lambda: 1000,
        )
        self.owner = SimpleNamespace(user_id="owner", role="user")
        self.admin = SimpleNamespace(user_id="admin", role="user")
        self.member = SimpleNamespace(user_id="member", role="user")
        self.allowed = {("owner", "integrations:manage"), ("admin", "integrations:manage")}
        self.consent_active = True
        self.service = WorkspaceOAuthCredentialService(
            vault,
            consent_check=lambda actor, workspace, provider, account, scopes: self.consent_active,
            authorize=lambda actor, action, workspace: (
                (actor.user_id, action) in self.allowed
                and workspace == "ws-" + "a" * 24
            ),
        )
        self.workspace = "ws-" + "a" * 24

    def store(self, actor):
        return self.service.store(
            actor=actor, workspace_id=self.workspace, provider_id="provider",
            account_id="account", access_token="access.token",
            refresh_token="refresh.token", expires_at=2000, scopes=["read"],
        )

    def test_owner_and_admin_can_store_and_retrieve_workspace_credentials(self):
        self.assertEqual(self.store(self.owner), 1)
        record = self.service.get_for_trusted_execution(
            actor=self.admin, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertEqual(record.access_token, "access.token")

    def test_member_cannot_read_or_write_credentials(self):
        self.store(self.owner)
        with self.assertRaises(WorkspaceOAuthCredentialAccessDenied):
            self.service.get_for_trusted_execution(
                actor=self.member, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )
        with self.assertRaises(WorkspaceOAuthCredentialAccessDenied):
            self.store(self.member)

    def test_cross_workspace_access_is_denied(self):
        self.store(self.owner)
        with self.assertRaises(WorkspaceOAuthCredentialAccessDenied):
            self.service.get_for_trusted_execution(
                actor=self.owner, workspace_id="ws-" + "b" * 24,
                provider_id="provider", account_id="account",
            )

    def test_workspace_namespace_is_separate_from_personal_owner_namespace(self):
        self.store(self.owner)
        self.assertIsNone(self.service.vault.get(
            owner_id=self.workspace, provider_id="provider", account_id="account",
        ))
        self.assertIsNotNone(self.service.vault.get(
            owner_id="workspace:" + self.workspace,
            provider_id="provider", account_id="account",
        ))


    def test_revoked_consent_blocks_secret_retrieval_and_new_storage(self):
        self.store(self.owner)
        self.consent_active = False
        with self.assertRaises(WorkspaceOAuthConsentRequired):
            self.service.get_for_trusted_execution(
                actor=self.owner, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )
        with self.assertRaises(WorkspaceOAuthConsentRequired):
            self.service.store(
                actor=self.owner, workspace_id=self.workspace, provider_id="provider",
                account_id="new-account", access_token="access.token",
                refresh_token=None, expires_at=2000, scopes=["read"],
            )

    def test_authorization_callback_failure_fails_closed(self):
        denied = WorkspaceOAuthCredentialService(
            self.service.vault, authorize=lambda *_: (_ for _ in ()).throw(RuntimeError()),
            consent_check=lambda *_: True,
        )
        with self.assertRaises(WorkspaceOAuthCredentialAccessDenied):
            denied.store(
                actor=self.owner, workspace_id=self.workspace, provider_id="provider",
                account_id="other", access_token="access.token", refresh_token=None,
                expires_at=2000, scopes=[],
            )


if __name__ == "__main__":
    unittest.main()
