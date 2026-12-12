import json
import unittest

from core.mcp_client import MCPHTTPClient, MCPError

class _Transport:
    def __init__(self, headers=None):
        self.headers = headers or {}
    def post_json(self, endpoint, *, payload, headers):
        return 200, {"content-type": "application/json", **self.headers}, json.dumps({
            "jsonrpc": "2.0", "id": payload["id"], "result": {"content": []},
        }).encode()

class MCPProviderReceiptTransportTests(unittest.TestCase):
    def test_receipt_header_is_forwarded_with_exact_execution_identity(self):
        captured = []
        client = MCPHTTPClient(
            "https://mcp.example/mcp", allowed_hosts=("mcp.example",),
            allowed_tools=("read_profile",), http_transport=_Transport({
                "MCP-Execution-Receipt": "signed-receipt-envelope",
            }), provider_receipt_sink=lambda receipt, execution_id, call_id: captured.append(
                (receipt, execution_id, call_id)
            ),
        )
        client._rpc("tools/call", {"name": "read_profile", "arguments": {}},
                    receipt_context=("a" * 64, "call_1"))
        self.assertEqual(captured, [("signed-receipt-envelope", "a" * 64, "call_1")])

    def test_absent_receipt_header_does_not_fabricate_evidence(self):
        captured = []
        client = MCPHTTPClient(
            "https://mcp.example/mcp", allowed_hosts=("mcp.example",),
            allowed_tools=("read_profile",), http_transport=_Transport(),
            provider_receipt_sink=lambda *args: captured.append(args),
        )
        client._rpc("tools/call", {"name": "read_profile", "arguments": {}},
                    receipt_context=("a" * 64, "call_1"))
        self.assertEqual(captured, [])

    def test_invalid_receipt_header_fails_closed(self):
        client = MCPHTTPClient(
            "https://mcp.example/mcp", allowed_hosts=("mcp.example",),
            allowed_tools=("read_profile",), http_transport=_Transport({
                "mcp-execution-receipt": "x" * 17000,
            }), provider_receipt_sink=lambda *args: None,
        )
        with self.assertRaises(MCPError):
            client._rpc("tools/call", {"name": "read_profile", "arguments": {}},
                        receipt_context=("a" * 64, "call_1"))

    def test_sink_failure_fails_closed(self):
        def fail(*_args):
            raise RuntimeError("storage unavailable")
        client = MCPHTTPClient(
            "https://mcp.example/mcp", allowed_hosts=("mcp.example",),
            allowed_tools=("read_profile",), http_transport=_Transport({
                "mcp-execution-receipt": "signed-receipt-envelope",
            }), provider_receipt_sink=fail,
        )
        with self.assertRaises(MCPError):
            client._rpc("tools/call", {"name": "read_profile", "arguments": {}},
                        receipt_context=("a" * 64, "call_1"))

if __name__ == "__main__":
    unittest.main()