import asyncio
import json
import unittest
from types import SimpleNamespace

from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from core.oauth_disconnect_service import OAuthDisconnectError


class FakeAuth:
    def resolve_session(self, token):
        return SimpleNamespace(user_id="owner") if token == "valid-session-token-1234567890" else None


class FakeRegistry:
    def __init__(self):
        self.records = {("owner", "provider", "account"): SimpleNamespace(
            provider_id="provider", account_id="account", scopes=("read",), connected_at=100, generation=1
        )}
    def list_for_owner(self, *, owner_id):
        return list(self.records.values()) if owner_id == "owner" else []
    def get(self, *, owner_id, provider_id, account_id):
        return self.records.get((owner_id, provider_id, account_id))
    def remove(self, *, owner_id, provider_id, account_id, expected_generation=None):
        key = (owner_id, provider_id, account_id)
        record = self.records.get(key)
        if record is None or (expected_generation is not None and record.generation != expected_generation):
            return False
        del self.records[key]
        return True


class FakeDisconnect:
    def __init__(self, result=None):
        self.result = result or {"disconnected": True, "revocation_attempted": True, "remote_revoked": False}
        self.calls = []
    def disconnect(self, *, owner_id, account_id):
        self.calls.append((owner_id, account_id))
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
        request_headers = list(headers) if headers is not None else (
            [(b"authorization", f"Bearer {token}".encode())] if token else []
        )
        scope = {"type": "http", "method": method, "path": path, "headers": request_headers}
        asyncio.run(self.app(scope, receive, send))
        start = sent[0]
        body = json.loads(sent[1]["body"])
        return start["status"], body

    def test_requires_authenticated_owner_session(self):
        status, body = self.request("GET", "/v1/integrations/oauth/connections")
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "authentication_required")

    def test_rejects_short_bearer_token(self):
        status, body = self.request(
            "GET", "/v1/integrations/oauth/connections", token="short"
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "authentication_required")

    def test_rejects_duplicate_authorization_headers(self):
        status, body = self.request(
            "GET", "/v1/integrations/oauth/connections",
            headers=[
                (b"authorization", b"Bearer valid-session"),
                (b"Authorization", b"Bearer attacker-session"),
            ],
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "authentication_required")

    def test_lists_only_non_secret_owner_metadata(self):
        status, body = self.request("GET", "/v1/integrations/oauth/connections", "valid-session-token-1234567890")
        self.assertEqual(status, 200)
        self.assertEqual(body["connections"][0]["provider_id"], "provider")
        self.assertNotIn("access_token", str(body))
        self.assertNotIn("refresh_token", str(body))

    def test_disconnects_locally_even_if_remote_revocation_failed(self):
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account", "valid-session-token-1234567890"
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["disconnected"])
        self.assertFalse(body["remote_revoked"])
        self.assertEqual(self.registry.records, {})

    def test_unknown_owner_connection_is_not_disconnected(self):
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/other", "valid-session-token-1234567890"
        )
        self.assertEqual(status, 404)
        self.assertEqual(self.disconnect.calls, [])


    def test_disconnect_does_not_remove_newer_registry_generation(self):
        original = self.registry.records[("owner", "provider", "account")]
        class ReconnectingDisconnect(FakeDisconnect):
            def disconnect(inner_self, *, owner_id, account_id):
                self.registry.records[("owner", "provider", "account")] = SimpleNamespace(
                    provider_id="provider", account_id="account",
                    scopes=("write",), connected_at=101, generation=2,
                )
                return {"disconnected": True, "revocation_attempted": True, "remote_revoked": True}
        self.disconnect = ReconnectingDisconnect()
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account", "valid-session-token-1234567890"
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "connection_changed_during_disconnect")
        self.assertEqual(
            self.registry.records[("owner", "provider", "account")].generation, 2
        )
    def test_failed_disconnect_keeps_registry_entry(self):
        self.disconnect.result = {"disconnected": False}
        status, _ = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account", "valid-session-token-1234567890"
        )
        self.assertEqual(status, 502)
        self.assertTrue(self.registry.records)

    def test_stale_credential_generation_returns_conflict_and_preserves_registry(self):
        class StaleDisconnect:
            def disconnect(inner_self, *, owner_id, account_id):
                raise OAuthDisconnectError("credential_changed_during_disconnect")
        self.disconnect = StaleDisconnect()
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account",
            "valid-session-token-1234567890",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "connection_changed_during_disconnect")
        self.assertIn(("owner", "provider", "account"), self.registry.records)

    def test_non_conflict_disconnect_error_is_not_misreported_as_generation_conflict(self):
        class FailedDisconnect:
            def disconnect(inner_self, *, owner_id, account_id):
                raise OAuthDisconnectError("local_credential_disconnect_failed")
        self.disconnect = FailedDisconnect()
        status, body = self.request(
            "DELETE", "/v1/integrations/oauth/connections/provider/account",
            "valid-session-token-1234567890",
        )
        self.assertEqual(status, 502)
        self.assertEqual(body["error"], "disconnect_failed")
        self.assertIn(("owner", "provider", "account"), self.registry.records)


if __name__ == "__main__":
    unittest.main()
