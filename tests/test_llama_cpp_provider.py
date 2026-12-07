import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from providers.llama_cpp import LlamaCppProvider
from providers.agent_adapter import ProviderAgentAdapter
from core.agent_execution_loop import AgentExecutionLoop
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol


class _Handler(BaseHTTPRequestHandler):
    mode = "ok"
    requests = 0

    def log_message(self, *_args):
        pass

    def do_GET(self):
        type(self).requests += 1
        if type(self).mode == "slow":
            time.sleep(1.4)
        if type(self).mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/v1/models")
            self.end_headers()
            return
        body = json.dumps({"data": [{"id": "test-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        type(self).requests += 1
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        if type(self).mode == "oversize":
            body = b" " * 1024
        elif type(self).mode == "nan":
            body = b'{"choices":[{"message":{"content":NaN,"tool_calls":[]}}]}'
        else:
            body = json.dumps({"choices": [{"message": {
                "content": "ok", "tool_calls": []
            }, "finish_reason": "stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LlamaCppProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d/v1" % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        _Handler.mode = "ok"
        _Handler.requests = 0
        self.provider = LlamaCppProvider("test-model", base_url=self.base_url, timeout=2)

    def test_models_endpoint_reports_server_reachability(self):
        self.assertTrue(self.provider.is_available())
        self.assertEqual(_Handler.requests, 1)

    def test_redirect_is_not_followed(self):
        _Handler.mode = "redirect"
        self.assertFalse(self.provider.is_available())
        self.assertEqual(_Handler.requests, 1)


    def test_request_timeout_is_enforced(self):
        _Handler.mode = "slow"
        provider = LlamaCppProvider("test-model", base_url=self.base_url, timeout=1)
        started = time.monotonic()
        with self.assertRaises(RuntimeError):
            provider.is_available()
        self.assertGreaterEqual(time.monotonic() - started, 0.8)

    def test_oversized_response_is_rejected(self):
        _Handler.mode = "oversize"
        with self.assertRaisesRegex(RuntimeError, "size limit"):
            self.provider._request("/chat/completions", payload={"model": "test"}, limit=32)



    def test_non_standard_json_constant_is_rejected(self):
        _Handler.mode = "nan"
        with self.assertRaisesRegex(RuntimeError, "invalid JSON"):
            self.provider.generate_chat(
                messages=[{"role": "user", "content": "hello"}],
                tools=[], tool_choice="none",
            )


    def test_rejects_non_function_tool_call_type(self):
        provider = LlamaCppProvider("test-model")
        provider._request = lambda *args, **kwargs: {"choices": [{
            "message": {"content": "", "tool_calls": [{
                "id": "call_bad", "type": "computer", "function": {
                    "name": "echo", "arguments": "{}",
                },
            }]},
        }]}
        tools = [{"type": "function", "function": {
            "name": "echo", "description": "Echo",
            "parameters": {"type": "object", "properties": {}},
        }}]
        with self.assertRaisesRegex(RuntimeError, "malformed tool-call"):
            provider.generate_chat(
                messages=[{"role": "user", "content": "run"}],
                tools=tools,
            )

    def test_rejects_extra_function_call_fields(self):
        provider = LlamaCppProvider("test-model")
        provider._request = lambda *args, **kwargs: {"choices": [{
            "message": {"content": "", "tool_calls": [{
                "id": "call_bad", "type": "function", "function": {
                    "name": "echo", "arguments": "{}", "command": "unexpected",
                },
            }]},
        }]}
        tools = [{"type": "function", "function": {
            "name": "echo", "description": "Echo",
            "parameters": {"type": "object", "properties": {}},
        }}]
        with self.assertRaisesRegex(RuntimeError, "malformed tool-call"):
            provider.generate_chat(
                messages=[{"role": "user", "content": "run"}],
                tools=tools,
            )

    def test_rejects_non_boolean_strict_schema_flag(self):
        provider = LlamaCppProvider("test-model")
        tools = [{"type": "function", "function": {
            "name": "echo", "description": "Echo", "strict": "true",
            "parameters": {"type": "object", "properties": {}},
        }}]
        with self.assertRaisesRegex(ValueError, "tool definition is invalid"):
            provider.generate_chat(
                messages=[{"role": "user", "content": "run"}],
                tools=tools,
            )

    def test_tool_proposal_round_trips_through_agent_loop_guard(self):
        class AllowEcho:
            def authorize_tool(self, name):
                return name == "echo"

        invoked = []
        runtime = GuardedToolRuntime(
            {"echo": lambda raw: invoked.append(json.loads(raw)) or "echoed"},
            AllowEcho(),
        )
        provider = LlamaCppProvider("test-model")
        responses = iter([
            {"choices": [{"message": {"content": "", "tool_calls": [{
                "id": "call_echo_1",
                "type": "function",
                "function": {"name": "echo", "arguments": "{\\"value\\": \\"hello\\"}"},
            }]}, "finish_reason": "tool_calls"}]},
            {"choices": [{"message": {"content": "Done", "tool_calls": []},
                          "finish_reason": "stop"}]},
        ])
        provider._request = lambda *args, **kwargs: next(responses)
        adapter = ProviderAgentAdapter(provider)
        loop = AgentExecutionLoop(adapter, StructuredToolProtocol(runtime))
        tools = [{"type": "function", "function": {
            "name": "echo", "description": "Echo a value",
            "parameters": {"type": "object", "properties": {"value": {"type": "string"}}},
        }}]
        result = loop.run("Echo hello", tools=tools)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.text, "Done")
        self.assertEqual(invoked, [{"value": "hello"}])

    def test_chat_completion_uses_expected_openai_endpoint(self):
        result = self.provider.generate_chat(
            messages=[{"role": "user", "content": "hello"}],
            tools=[],
            tool_choice="none",
        )
        self.assertEqual(result["text"], "ok")
        self.assertEqual(result["tool_calls"], {"tool_calls": []})


if __name__ == "__main__":
    unittest.main()
