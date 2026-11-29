import json
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from core.mcp_client import MCPError, MCPHTTPClient


class _Transport:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def post_json(self, endpoint, *, payload, headers):
        self.requests.append((endpoint, payload, headers))
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": payload.get("id"),
            "result": self.result,
        }).encode()
        return 200, {"content-type": "application/json"}, body


class MCPHTTPAuthorizationTests(unittest.TestCase):
    def _client(self, provider):
        with patch.object(MCPHTTPClient, "_validate_endpoint",
                          return_value="https://mcp.example.com/mcp"):
            transport = _Transport({"ok": True})
            client = MCPHTTPClient(
                "https://mcp.example.com/mcp",
                allowed_hosts=["mcp.example.com"],
                access_token_provider=provider,
                http_transport=transport,
            )
        client._test_transport = transport
        return client

    def test_injected_token_is_sent_as_bearer_header(self):
        client = self._client(lambda: "opaque.token-123")
        self.assertEqual(client._rpc("tools/list", {}), {"ok": True})
        self.assertEqual(
            client._test_transport.requests[0][2]["Authorization"],
            "Bearer opaque.token-123",
        )

    def test_token_provider_is_called_for_each_request(self):
        tokens = iter(["first-token", "second-token"])
        client = self._client(lambda: next(tokens))
        client._rpc("one")
        client._rpc("two")
        self.assertEqual(
            [r[2]["Authorization"] for r in client._test_transport.requests],
            ["Bearer first-token", "Bearer second-token"],
        )

    def test_absent_provider_keeps_public_mcp_behavior(self):
        client = self._client(None)
        client._rpc("tools/list", {})
        self.assertNotIn("Authorization", client._test_transport.requests[0][2])

    def test_invalid_or_unavailable_credentials_fail_closed_without_leaking(self):
        for provider in (
            lambda: "token\r\nX-Injected: yes",
            lambda: "contains spaces",
            lambda: "",
            lambda: "x" * 8193,
            lambda: (_ for _ in ()).throw(RuntimeError("secret-token-value")),
        ):
            client = self._client(provider)
            with self.subTest(provider=provider), self.assertRaises(MCPError) as raised:
                client._rpc("tools/list", {})
            self.assertNotIn("secret-token-value", str(raised.exception))
            self.assertEqual(client._test_transport.requests, [])


    def test_transport_failure_under_lease_is_not_misclassified_as_predispatch(self):
        events = []
        @contextmanager
        def lease():
            events.append("acquired")
            try:
                yield
            finally:
                events.append("released")

        def provider():
            import time
            return ("opaque-token", time.monotonic() + 30, "owner:provider:account", lease)

        client = self._client(provider)
        client._http.post_json = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("transport failed after dispatch")
        )
        with self.assertRaisesRegex(RuntimeError, "transport failed after dispatch"):
            client._rpc("tools/call", {"name": "write"})
        self.assertEqual(events, ["acquired", "released"])

    def test_lease_acquisition_failure_blocks_before_transport(self):
        @contextmanager
        def lease():
            raise RuntimeError("lease unavailable")
            yield

        import time
        client = self._client(lambda: (
            "opaque-token", time.monotonic() + 30, "owner:provider:account", lease
        ))
        with self.assertRaisesRegex(MCPError, "lease could not be acquired"):
            client._rpc("tools/list", {})
        self.assertEqual(client._test_transport.requests, [])

    def test_provider_must_be_callable(self):
        with patch.object(MCPHTTPClient, "_validate_endpoint",
                          return_value="https://mcp.example.com/mcp"):
            with self.assertRaises(TypeError):
                MCPHTTPClient(
                    "https://mcp.example.com/mcp",
                    allowed_hosts=["mcp.example.com"],
                    access_token_provider="plaintext-token",
                )

    def test_expiring_token_metadata_is_preserved_and_sent(self):
        import time
        client = self._client(lambda: ("short-lived-token", time.monotonic() + 30))
        self.assertEqual(client._rpc("tools/list", {}), {"ok": True})
        self.assertEqual(
            client._test_transport.requests[0][2]["Authorization"],
            "Bearer short-lived-token",
        )

    def test_expired_token_is_rejected_before_transport_dispatch(self):
        import time
        client = self._client(lambda: ("expired-token", time.monotonic() - 1))
        with self.assertRaisesRegex(MCPError, "credentials have expired"):
            client._rpc("tools/list", {})
        self.assertEqual(client._test_transport.requests, [])

    def test_token_expiring_while_waiting_for_dispatch_is_blocked_and_audited(self):
        events = []
        client = self._client(lambda: ("near-expiry-token", 100.5))
        client.allowed_tools = frozenset({"publish"})
        client.approver = lambda _name, _arguments: True
        client._initialized = True
        client._execution_audit = lambda event, _invocation, _name: events.append(event)
        with patch("core.mcp_client.time.monotonic", side_effect=[100.0, 101.0]):
            with self.assertRaisesRegex(MCPError, "expired before dispatch"):
                client.call_tool("publish", {})
        self.assertEqual(events, ["execution_started", "execution_blocked"])
        self.assertEqual(client._test_transport.requests, [])

    def test_strict_principal_binding_rejects_legacy_credentials(self):
        with patch.object(MCPHTTPClient, "_validate_endpoint",
                          return_value="https://mcp.example.com/mcp"):
            transport = _Transport({"ok": True})
            client = MCPHTTPClient(
                "https://mcp.example.com/mcp", allowed_hosts=["mcp.example.com"],
                access_token_provider=lambda: "opaque-token",
                require_principal_binding=True, http_transport=transport,
            )
        with self.assertRaisesRegex(MCPError, "stable principal identifier"):
            client._rpc("initialize", {})
        self.assertEqual(transport.requests, [])

    def test_principal_switch_is_blocked_for_session_requests(self):
        import time
        principal = ["account-A"]
        client = self._client(lambda: ("opaque-token", time.monotonic() + 30, principal[0]))
        client._require_principal_binding = True
        client._session_principal_id = "account-A"
        client._initialized = True
        client.session_id = "session-A"
        principal[0] = "account-B"
        with self.assertRaisesRegex(MCPError, "principal changed"):
            client._rpc("tools/list", {})
        self.assertEqual(client._test_transport.requests, [])

    def test_same_principal_token_refresh_is_allowed(self):
        import time
        client = self._client(lambda: ("refreshed-token", time.monotonic() + 30, "account-A"))
        client._require_principal_binding = True
        client._session_principal_id = "account-A"
        client._initialized = True
        self.assertEqual(client._rpc("tools/list", {}), {"ok": True})
        self.assertEqual(client._test_transport.requests[0][2]["Authorization"], "Bearer refreshed-token")

    def test_reinitialization_can_bind_a_new_principal(self):
        import time

        class _HandshakeTransport:
            def __init__(self):
                self.methods = []

            def post_json(self, endpoint, *, payload, headers):
                self.methods.append(payload["method"])
                if payload["method"] == "initialize":
                    body = json.dumps({
                        "jsonrpc": "2.0", "id": payload["id"],
                        "result": {"protocolVersion": "2025-03-26",
                                   "capabilities": {}, "serverInfo": {}},
                    }).encode()
                    return 200, {"content-type": "application/json",
                                 "mcp-session-id": "session-B"}, body
                return 202, {"mcp-session-id": "session-B"}, b""

        transport = _HandshakeTransport()
        principals = iter(["account-B", "account-B"])
        with patch.object(MCPHTTPClient, "_validate_endpoint",
                          return_value="https://mcp.example.com/mcp"):
            client = MCPHTTPClient(
                "https://mcp.example.com/mcp", allowed_hosts=["mcp.example.com"],
                access_token_provider=lambda: ("token", time.monotonic() + 30, next(principals)),
                require_principal_binding=True, http_transport=transport,
            )
        client.initialize()
        self.assertEqual(client._session_principal_id, "account-B")
        self.assertEqual(transport.methods, ["initialize", "notifications/initialized"])


if __name__ == "__main__":
    unittest.main()
