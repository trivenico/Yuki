import asyncio
import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.workspace_oauth import AuthenticatedWorkspaceOAuthAPI
from core.auth import BuiltInAuthService
from core.oauth_credential_vault import SQLiteOAuthCredentialVault
from core.workspace_oauth_credentials import WorkspaceOAuthCredentialService
from core.workspace_oauth_lifecycle import WorkspaceOAuthLifecycleService
from core.workspace_oauth_registry import SQLiteWorkspaceOAuthRegistry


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


class Downstream:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b""})


class WorkspaceOAuthAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.db"), password_iterations=100_000)
        self.user = self.auth.bootstrap_admin("workspace-owner", "a secure owner password")
        self.session = self.auth.authenticate("workspace-owner", "a secure owner password")
        self.workspace = "ws-" + "a" * 24
        authorize = lambda actor, action, workspace: (
            getattr(actor, "user_id", None) == self.user.user_id
            and workspace == self.workspace
            and action in {"integrations:manage", "integrations:read", "workspace:audit:read"}
        )
        self.registry = SQLiteWorkspaceOAuthRegistry(
            str(root / "registry.db"), authorize=authorize,
        )
        vault = SQLiteOAuthCredentialVault(
            str(root / "vault.db"), cipher=Cipher(), hmac_key=b"h" * 32,
        )
        credentials = WorkspaceOAuthCredentialService(
            vault, authorize=authorize,
            consent_check=lambda actor, workspace, provider, account, scopes: self.registry.has_active_consent(
                actor=actor, workspace_id=workspace, provider_id=provider,
                account_id=account, scopes=scopes,
            ),
        )
        lifecycle = WorkspaceOAuthLifecycleService(credentials, self.registry)
        self.api = AuthenticatedWorkspaceOAuthAPI(
            Downstream(), self.auth, self.registry, lifecycle,
        )

    def request(self, method, path, payload=None, token=None):
        async def run():
            sent, consumed = [], False
            body = json.dumps(payload).encode() if payload is not None else b""
            async def receive():
                nonlocal consumed
                if consumed:
                    return {"type": "http.disconnect"}
                consumed = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            headers = [] if token is None else [(b"authorization", ("Bearer " + token).encode())]
            await self.api(
                {"type": "http", "method": method, "path": path, "headers": headers},
                receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def test_consent_and_connection_management_routes(self):
        base = f"/v1/workspaces/{self.workspace}/integrations/oauth"
        status, body = self.request(
            "POST", base + "/consents",
            {"provider_id": "sample", "account_id": "acct-1", "scopes": ["read", "write"]},
            self.session.token,
        )
        self.assertEqual(status, 201, body)
        self.assertTrue(body["consent_granted"])
        status, body = self.request("GET", base + "/connections", token=self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(body["connections"], [])
        status, body = self.request(
            "DELETE", base + "/connections/sample/acct-1", token=self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["consent_revoked"])
        events = self.registry.list_audit(
            actor=SimpleNamespace(user_id=self.user.user_id), workspace_id=self.workspace,
        )
        self.assertEqual(
            {event.action for event in events},
            {"consent.granted", "consent.revoked"},
        )

    def test_authentication_and_invalid_consent_payload(self):
        base = f"/v1/workspaces/{self.workspace}/integrations/oauth"
        status, body = self.request("GET", base + "/connections")
        self.assertEqual(status, 401)
        status, body = self.request(
            "POST", base + "/consents",
            {"provider_id": "sample", "account_id": "acct", "scopes": ["read"], "owner_id": "forged"},
            self.session.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(body, {"error": "invalid_request"})


if __name__ == "__main__":
    unittest.main()
