import asyncio
import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.workspace_oauth_authorization import AuthenticatedWorkspaceOAuthAuthorizationAPI
from core.auth import BuiltInAuthService
from core.oauth_authorization_service import OAuthAuthorizationService
from core.oauth_credential_vault import SQLiteOAuthCredentialVault
from core.workspace_oauth_authorization import (
    WorkspaceOAuthAuthorizationService, WorkspaceOAuthVaultAdapter,
)
from core.workspace_oauth_credentials import WorkspaceOAuthCredentialService
from core.workspace_oauth_registry import (
    SQLiteWorkspaceOAuthRegistry, WorkspaceOAuthConsentRequired,
)


class Cipher:
    def encrypt(self, plaintext, *, associated_data):
        return "k", hmac.new(b"c" * 32, associated_data + plaintext, hashlib.sha256).digest() + plaintext
    def decrypt(self, key_id, ciphertext, *, associated_data):
        tag, plaintext = ciphertext[:32], ciphertext[32:]
        if key_id != "k" or not hmac.compare_digest(
            tag, hmac.new(b"c" * 32, associated_data + plaintext, hashlib.sha256).digest()
        ):
            raise ValueError("invalid ciphertext")
        return plaintext


class Transactions:
    def __init__(self):
        self.created = []
    def create(self, **kwargs):
        self.created.append(kwargs)
        return 123456
    def consume(self, **kwargs):
        raise AssertionError("callback consumption is not part of this fixture")


class Transport:
    def request_form(self, endpoint, *, fields):
        return {"access_token": "access-token-123", "token_type": "Bearer",
                "expires_in": 3600, "scope": "read"}


class Identity:
    def verify(self, *, access_token):
        return {"subject": "account"}


class WorkspaceOAuthAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = "ws-" + "w" * 24
        self.actor = SimpleNamespace(user_id="owner")
        root = Path(self.temp.name)
        authorize = lambda actor, action, workspace: (
            getattr(actor, "user_id", None) == "owner"
            and action == "integrations:manage" and workspace == self.workspace
        )
        self.registry = SQLiteWorkspaceOAuthRegistry(
            str(root / "registry.db"), authorize=authorize,
        )
        self.registry.grant_consent(
            actor=self.actor, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account", scopes=["read"],
        )
        vault = SQLiteOAuthCredentialVault(
            str(root / "vault.db"), cipher=Cipher(), hmac_key=b"h" * 32,
        )
        credentials = WorkspaceOAuthCredentialService(
            vault, authorize=authorize,
            consent_check=lambda actor, workspace, provider, account, scopes:
                self.registry.has_active_consent(
                    actor=actor, workspace_id=workspace, provider_id=provider,
                    account_id=account, scopes=scopes,
                ),
        )
        self.adapter = WorkspaceOAuthVaultAdapter(
            credentials, actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.transactions = Transactions()
        base = OAuthAuthorizationService(
            transaction_store=self.transactions, credential_vault=self.adapter,
            transport=Transport(), provider_id="provider", account_id="account",
            client_id="client", authorization_endpoint="https://auth.example/authorize",
            token_endpoint="https://auth.example/token",
            allowed_authorization_hosts={"auth.example"},
            redirect_uri="https://yuki.example/callback",
            issuer="https://auth.example", resource="https://api.example",
            scopes=["read"], identity_verifier=Identity(),
        )
        self.service = WorkspaceOAuthAuthorizationService(base, self.adapter)


    def test_authenticated_api_starts_workspace_flow_only_for_bound_principal(self):
        auth = BuiltInAuthService(str(Path(self.temp.name) / "auth.db"), password_iterations=100_000)
        auth.bootstrap_admin("owner", "a secure owner password")
        session = auth.authenticate("owner", "a secure owner password")
        authenticated = auth.resolve_session(session.token)
        self.adapter.actor = authenticated
        self.registry._authorize = lambda actor, action, workspace: (
            getattr(actor, "user_id", None) == authenticated.user_id
            and action == "integrations:manage" and workspace == self.workspace
        )
        self.adapter.credentials._authorize = self.registry._authorize
        self.adapter.credentials._consent_check = lambda actor, workspace, provider, account, scopes: (
            self.registry.has_active_consent(
                actor=actor, workspace_id=workspace, provider_id=provider,
                account_id=account, scopes=scopes,
            )
        )
        calls = []
        api = AuthenticatedWorkspaceOAuthAuthorizationAPI(
            lambda *_: None, auth, self.registry,
            lambda actor, workspace, provider, account: (
                calls.append((actor.user_id, workspace, provider, account)) or self.service
            ),
        )
        async def request(path, token):
            sent = []
            delivered = False
            async def receive():
                nonlocal delivered
                if delivered:
                    return {"type": "http.request", "body": b"", "more_body": False}
                delivered = True
                return {"type": "http.request", "body": b"", "more_body": False}
            async def send(message):
                sent.append(message)
            await api(
                {"type": "http", "method": "POST", "path": path,
                 "headers": [(b"authorization", ("Bearer " + token).encode())]},
                receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        path = (
            f"/v1/workspaces/{self.workspace}/integrations/oauth/providers/"
            "provider/account/authorize"
        )
        status, payload = asyncio.run(request(path, session.token))
        self.assertEqual(status, 200)
        self.assertIn("authorization_url", payload)
        self.assertEqual(calls, [(authenticated.user_id, self.workspace, "provider", "account")])

        other_workspace = "ws-" + "z" * 24
        status, payload = asyncio.run(request(
            f"/v1/workspaces/{other_workspace}/integrations/oauth/providers/"
            "provider/account/authorize", session.token,
        ))
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "provider_not_configured")

    def test_begin_binds_transaction_to_workspace_and_authenticated_session(self):
        result = self.service.begin(session_id="authenticated-session-token")
        self.assertIn("authorization_url", result)
        self.assertEqual(self.transactions.created[0]["owner_id"], "workspace:" + self.workspace)
        self.assertEqual(self.transactions.created[0]["session_id"], "authenticated-session-token")

    def test_vault_adapter_persists_only_in_workspace_namespace(self):
        version = self.adapter.store(
            owner_id="workspace:" + self.workspace, provider_id="provider",
            account_id="account", access_token="access-token-123",
            refresh_token=None, expires_at=int(time.time()) + 3600, scopes=["read"],
        )
        self.assertEqual(version, 1)
        self.assertIsNotNone(self.adapter.credentials.vault.get(
            owner_id="workspace:" + self.workspace,
            provider_id="provider", account_id="account",
        ))
        self.assertIsNone(self.adapter.credentials.vault.get(
            owner_id="owner", provider_id="provider", account_id="account",
        ))

    def test_adapter_rejects_personal_or_other_workspace_owner_override(self):
        with self.assertRaises(PermissionError):
            self.adapter.store(
                owner_id="owner", provider_id="provider", account_id="account",
                access_token="access-token-123", refresh_token=None,
                expires_at=int(time.time()) + 3600, scopes=["read"],
            )

    def test_revoked_consent_blocks_workspace_token_persistence(self):
        self.registry.revoke_consent(
            actor=self.actor, actor_id="owner", workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        with self.assertRaises(WorkspaceOAuthConsentRequired):
            self.adapter.store(
                owner_id="workspace:" + self.workspace, provider_id="provider",
                account_id="account", access_token="access-token-123",
                refresh_token=None, expires_at=9999999999, scopes=["read"],
            )


if __name__ == "__main__":
    unittest.main()
