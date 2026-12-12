"""MCP HTTP client lifecycle and per-instance request serialization tests."""
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from core.mcp_client import MCPError, MCPHTTPClient


class EchoTransport:
    def __init__(self):
        self.ids = []
        self.lock = threading.Lock()

    def post_json(self, endpoint, *, payload, headers):
        with self.lock:
            self.ids.append(payload["id"])
        body = json.dumps({
            "jsonrpc": "2.0", "id": payload["id"], "result": {"ok": True},
        }).encode("utf-8")
        return 200, {"content-type": "application/json"}, body


class MCPHTTPClientLifecycleTests(unittest.TestCase):
    def test_close_is_idempotent_and_rejects_future_requests(self):
        transport = EchoTransport()
        client = MCPHTTPClient(
            "https://mcp.example/rpc", allowed_hosts={"mcp.example"},
            http_transport=transport,
        )
        client.close()
        client.close()
        with self.assertRaisesRegex(MCPError, "MCP client is closed"):
            client._rpc("ping")
        self.assertEqual(transport.ids, [])

    def test_context_manager_closes_client(self):
        transport = EchoTransport()
        client = MCPHTTPClient(
            "https://mcp.example/rpc", allowed_hosts={"mcp.example"},
            http_transport=transport,
        )
        with client:
            self.assertTrue(client._rpc("ping")["ok"])
        with self.assertRaisesRegex(MCPError, "MCP client is closed"):
            client._rpc("ping")

    def test_concurrent_requests_keep_response_ids_bound_to_each_request(self):
        transport = EchoTransport()
        client = MCPHTTPClient(
            "https://mcp.example/rpc", allowed_hosts={"mcp.example"},
            http_transport=transport,
        )
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: client._rpc("ping")["ok"], range(32)))
        self.assertEqual(results, [True] * 32)
        self.assertEqual(sorted(transport.ids), list(range(1, 33)))
        self.assertEqual(len(set(transport.ids)), 32)


if __name__ == "__main__":
    unittest.main()
