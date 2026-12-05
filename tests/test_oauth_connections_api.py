import asyncio
import json
import unittest
from types import SimpleNamespace

from api.oauth_connections import AuthenticatedOAuthConnectionAPI


class FakeAuth:
    def resolve_session(self, token):
        return SimpleNamespace(user_id="owner") if token == "valid-session-credential-123" else None


class FakeRegistry:
    def __init__(self):
        self.records = {("owner", "provider", "account"): SimpleNamespace(
            provider_id="provider", account_id="account", scopes=("read",), connected_at=100,
            generation=1, credential_generation="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            disconnect_claim=None,
        )}
    def list_for_owner(self, *, owner_id):
        return list(self.records.values()) if owner_id == "owner" else []
    def get(self, *, owner_id, provider_id, account_id):
        return self.records.get((owner_id, provider_id, account_id))
    def claim_disconnect(self, *, owner_id, provider_id, account_id,
                         expected_generation, expected_credential_generation):
        record = self.records.get((owner_id, provider_id, account_id))
        if (record is None or record.generation != expected_generation
                or record.credential_generation != expected_credential_generation
                or record.disconnect_claim is not None):
            return None
        record.disconnect_claim = "b" * 64
        return record.disconnect_claim
    def release_disconnect_claim(self, *, owner_id, provider_id, account_id, claim):
        record = self.records.get((owner_id, provider_id, account_id))
        if record is None or record.disconnect_claim != claim:
            return False
        record.disconnect_claim = None
        return True
    def complete_disconnect_claim(self, *, owner_id, provider_id, account_id, claim):
        record = self.records.get((owner_id, provider_id, account_id))
        if record is None or record.disconnect_claim != claim:
            return False
        self.records.pop((owner_id, provider_id, account_id), None)
        return True


class FakeDisconnect:
    def __init__(self, result=None):
        self.result = result or {"disconnected": True, "local_credential_deleted": True, "revocation_attempted": True, "remote_revoked": False}
        self.calls = []
    def disconnect(self, *, owner_id, account_id, expected_credential_generation):
        self.calls.append((owner_id, account_id, expected_credential_generation))
        return self.result


class OAuthConnectionAPITests(unittest.TestCase):
    def setUp(self):
        self.registry = FakeRegistry()
        self.disconnect = FakeDisconnect()
        self.app = AuthenticatedOAuthConnectionAPI(
            lambda *_: None, FakeAuth(), self.registry,
            lambda provider: self.disconnect if provider == "provider" else None,
        )

    def request(self, method, path, token=None, headers=None):
        sent = []
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        async def send(message):
            sent.append(message)
        scope = {"type": "http", "method": method, "path": path, "headers":
                 (headers if headers is not None else ([(b"authorization", f"Bearer {token}".encode())] if token else []))}
        asyncio.run(self.app(scope, receive, send))
        start = sent[0]
        body = json.loads(sent[1]["body"])
        return start["status"], body

    def test_requires_authenticated_owner_session(self):
        status, body = self.request("GET", "/v1/integrations/oauth/connections")
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "authentication_required")

    def test_lists_only_non_secret_owner_metadata(self):
        status, body = self.request("GET", "/v1/integrations/oauth/connections", "valid-session-credential-123")
        self.assertEqual(status, 200)
        self.assertEqual(body["connections"][0]["provider_id"], "provider")
        self.assertNotIn("access_token", str(body))
        self.assertNotIn("refresh_token", str(body))

    def test_disconnects_locally_even_if_remote_revocation_failed(self):
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account", "valid-session-credential-123"
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["disconnected"])
        self.assertTrue(body["local_credential_deleted"])
        self.assertFalse(body["remote_revoked"])
        self.assertEqual(self.registry.records, {})
        self.assertEqual(self.disconnect.calls, [("owner", "account", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")])

    def test_unknown_remote_outcome_disables_registry_but_retains_vault_evidence(self):
        self.disconnect.result = {
            "disconnected": True,
            "local_credential_deleted": False,
            "revocation_attempted": True,
            "remote_revoked": False,
        }
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account",
            "valid-session-credential-123",
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["disconnected"])
        self.assertFalse(body["local_credential_deleted"])
        self.assertTrue(body["revocation_attempted"])
        self.assertFalse(body["remote_revoked"])
        self.assertEqual(self.registry.records, {})

    def test_duplicate_authorization_headers_are_rejected(self):
        status, _ = self.request(
            "GET", "/v1/integrations/oauth/connections",
            headers=[(b"authorization", b"Bearer valid-session-credential-123"),
                     (b"authorization", b"Bearer valid-session-credential-123")],
        )
        self.assertEqual(status, 401)

    def test_registry_generation_change_returns_conflict(self):
        original_claim = self.registry.claim_disconnect
        def replace_then_claim(**kwargs):
            self.registry.records[("owner", "provider", "account")].generation = 2
            return original_claim(**kwargs)
        self.registry.claim_disconnect = replace_then_claim
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account", "valid-session-credential-123"
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "connection_generation_changed")
        self.assertTrue(self.registry.records)
        self.assertEqual(self.disconnect.calls, [])

    def test_unknown_owner_connection_is_not_disconnected(self):
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/other", "valid-session-credential-123"
        )
        self.assertEqual(status, 404)
        self.assertEqual(self.disconnect.calls, [])

    def test_failed_disconnect_keeps_registry_entry(self):
        self.disconnect.result = {"disconnected": False}
        status, _ = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account", "valid-session-credential-123"
        )
        self.assertEqual(status, 502)
        self.assertTrue(self.registry.records)
        self.assertIsNone(self.registry.records[("owner", "provider", "account")].disconnect_claim)

    def test_legacy_record_without_credential_generation_requires_reauthorization(self):
        self.registry.records[("owner", "provider", "account")].credential_generation = None
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account", "valid-session-credential-123"
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "connection_requires_reauthorization")
        self.assertEqual(self.disconnect.calls, [])

if __name__ == "__main__":
    unittest.main()
