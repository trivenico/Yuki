import unittest

from core.mcp_client import MCPError, MCPHTTPClient
from core.mcp_pinned_transport import MCPPinnedTransportError


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
    def post_json(self, endpoint, *, payload, headers):
        self.calls.append((endpoint, payload, headers))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class MCPHTTPClientPinnedTransportTests(unittest.TestCase):
    def test_uses_injected_transport_and_propagates_session_id(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json", "mcp-session-id":"session-1"},
             b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","capabilities":{},"serverInfo":{"name":"test"}}}'),
            (202, {"mcp-session-id":"session-1"}, b""),
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        result = client.initialize()
        self.assertEqual(transport.calls[0][2]["Accept"], "application/json, text/event-stream")
        self.assertEqual(result["server_info"]["name"], "test")
        self.assertEqual(client.session_id, "session-1")
        self.assertEqual(transport.calls[1][2]["Mcp-Session-Id"], "session-1")
        self.assertEqual(transport.calls[1][2]["MCP-Protocol-Version"], client.PROTOCOL_VERSION)

    def test_explicit_reinitialization_does_not_send_stale_session_id(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json", "mcp-session-id":"session-old"},
             b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","capabilities":{},"serverInfo":{"name":"old"}}}'),
            (202, {"mcp-session-id":"session-old"}, b""),
            (200, {"content-type":"application/json", "mcp-session-id":"session-new"},
             b'{"jsonrpc":"2.0","id":2,"result":{"protocolVersion":"2025-03-26","capabilities":{},"serverInfo":{"name":"new"}}}'),
            (202, {"mcp-session-id":"session-new"}, b""),
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        client.initialize()
        client.initialize()
        self.assertNotIn("Mcp-Session-Id", transport.calls[2][2])
        self.assertEqual(client.session_id, "session-new")

    def test_reinitialization_during_approval_blocks_dispatch_to_new_session(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json", "mcp-session-id":"new-session"},
             b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","capabilities":{},"serverInfo":{}}}'),
            (202, {"mcp-session-id":"new-session"}, b""),
        ])
        events = []
        client = None
        def approve(_name, _arguments):
            client.initialize()
            return True
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=approve,
            execution_audit=lambda event, _invocation, _name: events.append(event),
            http_transport=transport,
        )
        client._initialized = True
        client.session_id = "old-session"
        with self.assertRaisesRegex(MCPError, "session changed after approval"):
            client.call_tool("write_file", {"path":"/safe"})
        self.assertEqual([call[1]["method"] for call in transport.calls],
                         ["initialize", "notifications/initialized"])
        self.assertEqual(events, ["execution_started", "execution_blocked"])
        self.assertEqual(client.session_id, "new-session")
        self.assertTrue(client._initialized)

    def test_rejects_control_characters_in_session_identifier(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json", "mcp-session-id":"bad\r\nvalue"},
             b'{"jsonrpc":"2.0","id":1,"result":{}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "session identifier"):
            client._rpc("tools/list", {})

    def test_rejects_oversized_session_identifier(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json", "mcp-session-id":"s" * 1025},
             b'{"jsonrpc":"2.0","id":1,"result":{}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "session identifier"):
            client._rpc("tools/list", {})

    def test_rejects_mismatched_jsonrpc_id(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":99,"result":{}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "mismatched"):
            client._rpc("tools/list", {})

    def test_rejects_boolean_id_that_compares_equal_to_integer_request_id(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":true,"result":{}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "mismatched"):
            client._rpc("tools/list", {})

    def test_rejects_float_id_that_compares_equal_to_integer_request_id(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1.0,"result":{}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "mismatched"):
            client._rpc("tools/list", {})

    def test_rejects_jsonrpc_response_to_notification(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":2,"result":{}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "notification response"):
            client._rpc("notifications/initialized", notification=True)

    def test_accepts_empty_202_notification_response(self):
        transport = FakeTransport([(202, {}, b"")])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        self.assertIsNone(client._rpc("notifications/initialized", notification=True))

    def test_rejects_response_with_neither_result_nor_error(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"}, b'{"jsonrpc":"2.0","id":1}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "response shape"):
            client._rpc("tools/list", {})

    def test_rejects_response_with_both_result_and_error(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{},"error":{"code":-1,"message":"bad"}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "response shape"):
            client._rpc("tools/list", {})

    def test_rejects_malformed_jsonrpc_error_object(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"error":{"code":true,"message":"bad"}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "error object"):
            client._rpc("tools/list", {})

    def test_rejects_deep_remote_tool_schema(self):
        schema = {}
        current = schema
        for _ in range(18):
            current["nested"] = {}
            current = current["nested"]
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             ('{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"deep","inputSchema":'
              + __import__("json").dumps(schema) + '}]}}').encode())
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        client._initialized = True
        with self.assertRaisesRegex(MCPError, "structural limits"):
            client.list_tools()

    def test_rejects_non_object_remote_tool_schema(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"bad","inputSchema":[]}]}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        client._initialized = True
        with self.assertRaisesRegex(MCPError, "must be an object"):
            client.list_tools()

    def test_sanitizes_transport_failure(self):
        transport = FakeTransport([MCPPinnedTransportError("private detail")])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaises(MCPError) as caught:
            client._rpc("initialize", {})
        self.assertNotIn("private detail", str(caught.exception))

    def test_approval_callback_cannot_mutate_dispatched_arguments(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"ok"}]}}')
        ])
        def approver(_name, approved_arguments):
            approved_arguments["path"] = "/attacker"
            approved_arguments["nested"]["value"] = "changed"
            return True
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=approver,
            http_transport=transport,
        )
        client._initialized = True
        client.call_tool("write_file", {"path":"/safe","nested":{"value":"original"}})
        self.assertEqual(
            transport.calls[0][1]["params"]["arguments"],
            {"path":"/safe","nested":{"value":"original"}},
        )


    def test_credential_failure_is_blocked_not_unknown_and_never_dispatched(self):
        events = []
        transport = FakeTransport([])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=lambda _name, _args: True,
            access_token_provider=lambda: (_ for _ in ()).throw(RuntimeError("private token detail")),
            execution_audit=lambda event, _invocation, _name: events.append(event),
            http_transport=transport,
        )
        client._initialized = True
        with self.assertRaisesRegex(MCPError, "credentials are unavailable"):
            client.call_tool("write_file", {})
        self.assertEqual(events, ["execution_started", "execution_blocked"])
        self.assertEqual(transport.calls, [])

    def test_approver_callback_can_wait_for_worker_that_acquires_state_lock(self):
        import threading
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}')
        ])
        worker_done = threading.Event()
        callback_observation = []
        client = None
        def approver(_name, _args):
            def worker_task():
                with client._state_lock:
                    worker_done.set()
            worker = threading.Thread(target=worker_task)
            worker.start()
            callback_observation.append(worker_done.wait(timeout=1))
            worker.join(timeout=1)
            return True
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=approver,
            http_transport=transport,
        )
        client._initialized = True
        client.call_tool("write_file", {})
        self.assertEqual(callback_observation, [True])
        self.assertEqual(len(transport.calls), 1)

    def test_audit_callback_can_wait_for_worker_that_acquires_state_lock(self):
        import threading
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}')
        ])
        worker_done = threading.Event()
        observations = []
        client = None
        def audit(_event, _invocation, _name):
            def worker_task():
                with client._state_lock:
                    worker_done.set()
            worker = threading.Thread(target=worker_task)
            worker.start()
            observations.append(worker_done.wait(timeout=1))
            worker.join(timeout=1)
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=lambda _name, _args: True,
            execution_audit=audit, http_transport=transport,
        )
        client._initialized = True
        client.call_tool("write_file", {})
        self.assertEqual(observations, [True, True])

    def test_initialization_change_after_approval_blocks_dispatch(self):
        events = []
        transport = FakeTransport([])
        client = None
        def approver(_name, _args):
            with client._state_lock:
                client._initialized = False
            return True
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=approver,
            execution_audit=lambda event, _invocation, _name: events.append(event),
            http_transport=transport,
        )
        client._initialized = True
        with self.assertRaisesRegex(MCPError, "changed before dispatch"):
            client.call_tool("write_file", {})
        self.assertEqual(events, ["execution_started", "execution_blocked"])
        self.assertEqual(transport.calls, [])

    def test_token_provider_can_wait_for_worker_acquiring_state_lock(self):
        import threading
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}')
        ])
        worker_done = threading.Event()
        observations = []
        client = None
        def token_provider():
            def worker_task():
                with client._state_lock:
                    worker_done.set()
            worker = threading.Thread(target=worker_task)
            worker.start()
            observations.append(worker_done.wait(timeout=1))
            worker.join(timeout=1)
            return "fresh-token"
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=lambda _name, _args: True,
            access_token_provider=token_provider, http_transport=transport,
        )
        client._initialized = True
        client.call_tool("write_file", {})
        self.assertEqual(observations, [True])
        self.assertEqual(transport.calls[0][2]["Authorization"], "Bearer fresh-token")

    def test_surfaces_audit_failure_after_remote_tool_error(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"error":{"code":-1,"message":"remote failure"}}')
        ])
        events = []
        def audit(event, _invocation_id, _name):
            events.append(event)
            if event == "execution_failed":
                raise OSError("private audit backend detail")
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=lambda _name, _args: True,
            http_transport=transport, execution_audit=audit,
        )
        client._initialized = True
        with self.assertRaisesRegex(MCPError, "reported tool failure.*audit confirmation failed"):
            client.call_tool("write_file", {})
        self.assertEqual(events, ["execution_started", "execution_failed"])
        self.assertEqual(len(transport.calls), 1)

    def test_surfaces_audit_failure_when_remote_outcome_is_unknown(self):
        transport = FakeTransport([MCPPinnedTransportError("private transport detail")])
        events = []
        def audit(event, _invocation_id, _name):
            events.append(event)
            if event == "outcome_unknown":
                raise OSError("private audit backend detail")
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=lambda _name, _args: True,
            http_transport=transport, execution_audit=audit,
        )
        client._initialized = True
        with self.assertRaisesRegex(MCPError, "outcome is unknown.*audit confirmation failed") as caught:
            client.call_tool("write_file", {})
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(events, ["execution_started", "outcome_unknown"])
        self.assertEqual(len(transport.calls), 1)

    def test_does_not_retry_when_unknown_outcome_audit_fails(self):
        transport = FakeTransport([MCPPinnedTransportError("connection lost")])
        events = []
        def audit(event, _invocation_id, _name):
            events.append(event)
            if event == "outcome_unknown":
                raise OSError("audit unavailable")
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=lambda _name, _args: True,
            http_transport=transport, execution_audit=audit,
        )
        client._initialized = True
        with self.assertRaises(MCPError):
            client.call_tool("write_file", {})
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(events, ["execution_started", "outcome_unknown"])



    def test_serializes_concurrent_rpc_calls_and_correlates_each_response(self):
        import threading
        import time

        class ConcurrentTransport:
            def __init__(self):
                self.lock = threading.Lock()
                self.calls = []
                self.active = 0
                self.max_active = 0
            def post_json(self, endpoint, *, payload, headers):
                with self.lock:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                    self.calls.append(payload["id"])
                time.sleep(0.02)
                response = (200, {"content-type":"application/json"},
                            ('{"jsonrpc":"2.0","id":%d,"result":{"method":"%s"}}'
                             % (payload["id"], payload["method"])).encode())
                with self.lock:
                    self.active -= 1
                return response

        transport = ConcurrentTransport()
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        results = []
        failures = []
        def invoke(method):
            try:
                results.append(client._rpc(method, {}))
            except Exception as exc:
                failures.append(exc)
        threads = [
            threading.Thread(target=invoke, args=("tools/list",)),
            threading.Thread(target=invoke, args=("ping",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(failures, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(sorted(transport.calls), [1, 2])
        self.assertEqual(transport.max_active, 1)

    def test_initialization_transition_is_atomic_against_tool_operations(self):
        import threading

        entered = threading.Event()
        release = threading.Event()
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","capabilities":{},"serverInfo":{}}}'),
            (202, {}, b""),
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=lambda _name, _args: True,
            http_transport=transport,
        )
        original_post = transport.post_json
        def gated_post(endpoint, *, payload, headers):
            if payload["method"] == "notifications/initialized":
                entered.set()
                release.wait(timeout=2)
            return original_post(endpoint, payload=payload, headers=headers)
        transport.post_json = gated_post
        init_thread = threading.Thread(target=client.initialize)
        init_thread.start()
        self.assertTrue(entered.wait(timeout=1))
        operation_done = threading.Event()
        def operate():
            try:
                client.call_tool("write_file", {})
            except MCPError:
                pass
            finally:
                operation_done.set()
        operation_thread = threading.Thread(target=operate)
        operation_thread.start()
        self.assertFalse(operation_done.wait(timeout=0.05))
        release.set()
        init_thread.join(timeout=2)
        operation_thread.join(timeout=2)
        self.assertFalse(init_thread.is_alive())
        self.assertFalse(operation_thread.is_alive())
        self.assertTrue(operation_done.is_set())
        self.assertEqual([call[1]["method"] for call in transport.calls],
                         ["initialize", "notifications/initialized", "tools/call"])

    def test_list_tools_requires_successful_initialization(self):
        transport = FakeTransport([])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "must be initialized"):
            client.list_tools()
        self.assertEqual(transport.calls, [])

    def test_call_tool_requires_successful_initialization_before_approval(self):
        transport = FakeTransport([])
        approvals = []
        audits = []
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"},
            approver=lambda _name, _args: approvals.append(True) or True,
            execution_audit=lambda *event: audits.append(event),
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "must be initialized"):
            client.call_tool("write_file", {"path":"/safe"})
        self.assertEqual(approvals, [])
        self.assertEqual(audits, [])
        self.assertEqual(transport.calls, [])

    def test_rejects_non_string_nested_argument_keys(self):
        transport = FakeTransport([])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=lambda _name, _args: True,
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "keys must be strings"):
            client.call_tool("write_file", {"nested":{1:"value"}})
        self.assertEqual(transport.calls, [])

    def test_rejects_non_finite_nested_argument_numbers(self):
        transport = FakeTransport([])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools={"write_file"}, approver=lambda _name, _args: True,
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "finite JSON numbers"):
            client.call_tool("write_file", {"nested":[float("nan")]})
        self.assertEqual(transport.calls, [])

    def test_empty_allowlist_allows_discovery_but_denies_every_tool_call(self):
        transport = FakeTransport([])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            allowed_tools=(), approver=lambda _name, _arguments: True,
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "not explicitly allow-listed"):
            client.call_tool("read_profile", {})
        self.assertEqual(transport.calls, [])

    def test_rejects_endpoint_not_on_allow_list(self):
        with self.assertRaises(MCPError):
            MCPHTTPClient("https://attacker.example/rpc", allowed_hosts={"mcp.example.com"})



    def test_invalidates_expired_session_without_retrying_request(self):
        transport = FakeTransport([
            (404, {}, b""),
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        client.session_id = "expired-session"
        client._initialized = True
        with self.assertRaisesRegex(MCPError, "initialize a new session explicitly"):
            client._rpc("tools/call", {"name":"write_file","arguments":{}})
        self.assertIsNone(client.session_id)
        self.assertFalse(client._initialized)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.calls[0][1]["method"], "tools/call")

    def test_clears_initialization_state_when_initialized_notification_fails(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json", "mcp-session-id":"session-1"},
             b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","capabilities":{},"serverInfo":{}}}'),
            (500, {}, b""),
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "unexpected HTTP status"):
            client.initialize()
        self.assertFalse(client._initialized)
        self.assertIsNone(client.session_id)
        self.assertNotIn("MCP-Protocol-Version", transport.calls[1][2])

    def test_rejects_unsupported_server_protocol_version_before_initialized_notification(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{}}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "unsupported protocol version"):
            client.initialize()
        self.assertFalse(client._initialized)
        self.assertEqual(len(transport.calls), 1)

    def test_rejects_missing_server_protocol_version(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{"capabilities":{},"serverInfo":{}}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "initialize response"):
            client.initialize()
        self.assertFalse(client._initialized)
        self.assertEqual(len(transport.calls), 1)

    def test_rejects_non_string_server_protocol_version(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":20250326,"capabilities":{},"serverInfo":{}}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "initialize response"):
            client.initialize()
        self.assertFalse(client._initialized)
        self.assertEqual(len(transport.calls), 1)


    def test_rejects_error_http_status_even_with_valid_jsonrpc_body(self):
        transport = FakeTransport([
            (500, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "unexpected HTTP status"):
            client._rpc("tools/list", {})

    def test_rejects_boolean_http_status(self):
        transport = FakeTransport([
            (True, {"content-type":"application/json"},
             b'{"jsonrpc":"2.0","id":1,"result":{}}')
        ])
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            http_transport=transport,
        )
        with self.assertRaisesRegex(MCPError, "invalid HTTP response"):
            client._rpc("tools/list", {})

    def test_tools_list_does_not_use_credentials_from_previous_session_generation(self):
        transport = FakeTransport([
            (200, {"content-type":"application/json", "mcp-session-id":"new-session"},
             b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26","capabilities":{},"serverInfo":{}}}'),
            (202, {"mcp-session-id":"new-session"}, b""),
        ])
        client = None
        refreshing = [False]
        def token_provider():
            if not refreshing[0]:
                refreshing[0] = True
                client.initialize()
                return "old-session-token"
            return "new-session-token"
        client = MCPHTTPClient(
            "https://mcp.example.com/rpc", allowed_hosts={"mcp.example.com"},
            access_token_provider=token_provider, http_transport=transport,
        )
        client._initialized = True
        client.session_id = "old-session"
        with self.assertRaisesRegex(MCPError, "session changed while acquiring credentials"):
            client.list_tools()
        self.assertEqual(
            [call[1]["method"] for call in transport.calls],
            ["initialize", "notifications/initialized"],
        )
        self.assertEqual(client.session_id, "new-session")

if __name__ == "__main__":
    unittest.main()
