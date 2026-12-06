import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.oauth_credential_vault import SQLiteOAuthCredentialVault
from core.workspace_oauth_credentials import WorkspaceOAuthCredentialService
from core.workspace_oauth_lifecycle import WorkspaceOAuthLifecycleService
from core.workspace_oauth_registry import SQLiteWorkspaceOAuthRegistry


class TestCipher:
    def encrypt(self, plaintext, *, associated_data):
        tag = hmac.new(b"c" * 32, associated_data + plaintext, hashlib.sha256).digest()
        return "key", tag + plaintext

    def decrypt(self, key_id, ciphertext, *, associated_data):
        tag, plaintext = ciphertext[:32], ciphertext[32:]
        expected = hmac.new(b"c" * 32, associated_data + plaintext, hashlib.sha256).digest()
        if key_id != "key" or not hmac.compare_digest(tag, expected):
            raise ValueError("authentication failed")
        return plaintext


class WorkspaceOAuthLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = "ws-" + "x" * 24
        self.actor = SimpleNamespace(user_id="owner")
        authorize = lambda actor, action, workspace: (
            getattr(actor, "user_id", None) == "owner"
            and action in {"integrations:manage", "workspace:audit:read"} and workspace == self.workspace
        )
        vault = SQLiteOAuthCredentialVault(
            str(Path(self.temp.name) / "vault.db"), cipher=TestCipher(),
            hmac_key=b"h" * 32, clock=lambda: 100,
        )
        self.registry = SQLiteWorkspaceOAuthRegistry(
            str(Path(self.temp.name) / "registry.db"), authorize=authorize,
            clock=lambda: 100,
        )
        self.credentials = WorkspaceOAuthCredentialService(
            vault, authorize=authorize,
            consent_check=lambda actor, workspace, provider, account, scopes: self.registry.has_active_consent(
                actor=actor, workspace_id=workspace, provider_id=provider,
                account_id=account, scopes=scopes,
            ),
        )
        self.registry.grant_consent(
            actor=self.actor, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account", scopes=["read"],
        )
        self.credentials.store(
            actor=self.actor, workspace_id=self.workspace, provider_id="provider",
            account_id="account", access_token="access.token",
            refresh_token="refresh.token", expires_at=500, scopes=["read"],
        )
        self.registry.register(
            actor=self.actor, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account", scopes=["read"],
        )

    def test_disconnect_deletes_local_secret_and_revokes_consent(self):
        received = []
        service = WorkspaceOAuthLifecycleService(
            self.credentials, self.registry,
            provider_revoker=lambda provider, account, credential: (
                received.append((provider, account, credential.refresh_token)) or True
            ),
        )
        result = service.disconnect(
            actor=self.actor, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertTrue(result.credential_deleted)
        self.assertTrue(result.consent_revoked)
        self.assertTrue(result.provider_revocation_attempted)
        self.assertTrue(result.provider_revoked)
        self.assertEqual(received, [("provider", "account", "refresh.token")])
        self.assertIsNone(self.credentials.vault.get(
            owner_id="workspace:" + self.workspace,
            provider_id="provider", account_id="account",
        ))
        # Both events can share a frozen timestamp; random event IDs do not
        # establish semantic ordering for the audit assertion.
        self.assertCountEqual(
            [event.action for event in self.registry.list_audit(
                actor=self.actor, workspace_id=self.workspace,
            )],
            ["consent.granted", "connection.registered", "consent.revoked"],
        )

    def test_remote_revocation_failure_does_not_preserve_local_credentials(self):
        service = WorkspaceOAuthLifecycleService(
            self.credentials, self.registry,
            provider_revoker=lambda *_: (_ for _ in ()).throw(RuntimeError("offline")),
        )
        result = service.disconnect(
            actor=self.actor, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertTrue(result.credential_deleted)
        self.assertTrue(result.consent_revoked)
        self.assertTrue(result.provider_revocation_attempted)
        self.assertFalse(result.provider_revoked)
        self.assertIsNone(self.credentials.vault.get(
            owner_id="workspace:" + self.workspace,
            provider_id="provider", account_id="account",
        ))

    def test_retry_after_partial_completion_finishes_consent_revocation(self):
        self.credentials.disconnect(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        service = WorkspaceOAuthLifecycleService(self.credentials, self.registry)
        result = service.disconnect(
            actor=self.actor, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertFalse(result.credential_deleted)
        self.assertTrue(result.consent_revoked)
        self.assertFalse(result.provider_revocation_attempted)

    def test_unauthorized_actor_cannot_disconnect(self):
        denied = SimpleNamespace(user_id="member")
        service = WorkspaceOAuthLifecycleService(self.credentials, self.registry)
        with self.assertRaises(PermissionError):
            service.disconnect(
                actor=denied, actor_id="member", workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )


if __name__ == "__main__":
    unittest.main()
