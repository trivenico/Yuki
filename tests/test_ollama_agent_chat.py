import json
import unittest
import urllib.request
from unittest.mock import patch

from providers.ollama import OllamaProvider


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, limit):
        return self.payload[:limit]


class FakeOpener:
    def __init__(self, payload, requests):
        self.payload = payload
        self.requests = requests

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        return FakeResponse(self.payload)



class FakeNDJSONResponse:
    def __init__(self, lines):
        self.lines = [line if isinstance(line, bytes) else line.encode() for line in lines]
        self.closed = False
    def __enter__(self): return self
    def __exit__(self, *_):
        self.closed = True
        return False
    def readline(self, limit):
        if not self.lines: return b""
        line = self.lines.pop(0)
        return line[:limit + 1] if len(line) > limit else line

class FakeNDJSONOpener:
    def __init__(self, lines, requests):
        self.response = FakeNDJSONResponse(lines)
        self.requests = requests
    def open(self, request, timeout):
        self.requests.append((request, timeout))
        return self.response

class OllamaAgentChatTests(unittest.TestCase):
    def setUp(self):
        self.provider = OllamaProvider(model="test-model")
        self.messages = [
            {"role": "system", "content": "You are Yuki"},
            {"role": "user", "content": "Find a value"},
        ]
        self.tools = [{
            "type": "function",
            "function": {
                "name": "lookup", "description": "Look up a value",
                "parameters": {"type": "object", "properties": {
                    "key": {"type": "string"}}, "required": ["key"],
                    "additionalProperties": False},
            },
        }]
        self.requests = []

    def test_lists_installed_models_without_selecting_or_pulling(self):
        fake = FakeOpener({"models": [
            {"name": "qwen3:8b"}, {"name": "inkling-2-mini:latest"},
        ]}, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=fake):
            self.assertEqual(
                self.provider.list_models(),
                ["inkling-2-mini:latest", "qwen3:8b"],
            )
        self.assertEqual(self.requests[0][0].full_url, "http://127.0.0.1:11434/api/tags")
        self.assertEqual(self.provider.model, "test-model")
        self.assertEqual(self.requests[0][0].method, "GET")

    def test_model_discovery_rejects_invalid_duplicate_and_oversized_catalogs(self):
        for payload in (
            {"models": [{"name": "../unsafe"}]},
            {"models": [{"name": "same"}, {"name": "same"}]},
            {"models": [{}]},
            {"models": [{"name": "x"}] * 257},
            {"models": "not-a-list"},
        ):
            fake = FakeOpener(payload, self.requests)
            with patch("providers.ollama.urllib.request.build_opener", return_value=fake):
                with self.assertRaises(RuntimeError):
                    self.provider.list_models()

    def test_model_discovery_rejects_redirects(self):
        fake = FakeOpener({"models": []}, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=fake) as build_opener:
            self.assertEqual(self.provider.list_models(), [])
        handler = build_opener.call_args.args[0]
        self.assertIsNone(handler.redirect_request(
            None, None, 302, "Found", {}, "https://attacker.example/collect"
        ))

    def test_availability_probe_rejects_redirects(self):
        fake = FakeOpener({"models": [{"name": "test-model:latest"}]}, self.requests)
        with patch("providers.ollama.urllib.request.urlopen") as legacy_urlopen, \
             patch("providers.ollama.urllib.request.build_opener", return_value=fake) as build_opener:
            self.assertTrue(self.provider.is_available())
        legacy_urlopen.assert_not_called()
        handler = build_opener.call_args.args[0]
        self.assertIsInstance(handler, urllib.request.HTTPRedirectHandler)
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://attacker.example/collect"))
        self.assertEqual(self.requests[0][0].full_url, "http://127.0.0.1:11434/api/tags")
        self.assertEqual(self.requests[0][1], 5)

    def test_generate_rejects_redirects(self):
        fake = FakeOpener({"response": "Hello"}, self.requests)
        with patch("providers.ollama.urllib.request.urlopen") as legacy_urlopen, \
             patch("providers.ollama.urllib.request.build_opener", return_value=fake) as build_opener:
            self.assertEqual(self.provider.generate("hello"), "Hello")
        legacy_urlopen.assert_not_called()
        handler = build_opener.call_args.args[0]
        self.assertIsInstance(handler, urllib.request.HTTPRedirectHandler)
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://attacker.example/collect"))
        self.assertEqual(self.requests[0][0].full_url, "http://127.0.0.1:11434/api/generate")

    def test_preserves_roles_and_normalizes_tool_proposal_without_execution(self):
        fake = FakeOpener({"message": {"content": "", "tool_calls": [{
            "function": {"name": "lookup", "arguments": {"key": "value"}}
        }]}}, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=fake):
            result = self.provider.generate_chat(messages=self.messages, tools=self.tools)
        request, timeout = self.requests[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(payload["messages"], self.messages)
        self.assertEqual(result["tool_calls"]["tool_calls"][0]["name"], "lookup")
        self.assertEqual(result["tool_calls"]["tool_calls"][0]["arguments"], {"key": "value"})
        self.assertEqual(timeout, self.provider.timeout)

    def test_no_tool_choice_omits_tools(self):
        fake = FakeOpener({"message": {"content": "Hello", "tool_calls": []}}, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=fake):
            result = self.provider.generate_chat(messages=self.messages, tools=self.tools, tool_choice="none")
        self.assertNotIn("tools", json.loads(self.requests[0][0].data))
        self.assertEqual(result["text"], "Hello")

    def test_invalid_transcripts_and_tool_definitions_fail_before_network(self):
        with self.assertRaises(ValueError):
            self.provider.generate_chat(messages=[{"role": [], "content": "x"}], tools=[])
        with self.assertRaises(ValueError):
            self.provider.generate_chat(messages=self.messages, tools=[{}] * 33)
        with self.assertRaises(ValueError):
            self.provider.generate_chat(messages=self.messages, tools=self.tools, tool_choice="sometimes")
        with self.assertRaises(ValueError):
            self.provider.generate_chat(messages=self.messages, tools=self.tools, tool_choice=[])
        with self.assertRaises(ValueError):
            list(self.provider.generate_chat_stream(
                messages=[{"role": [], "content": "x"}], tools=[]))
        with self.assertRaises(ValueError):
            list(self.provider.generate_chat_stream(
                messages=self.messages, tools=self.tools, tool_choice=[]))
        self.assertEqual(self.requests, [])

    def test_required_tool_choice_rejects_text_only_response(self):
        fake = FakeOpener({"message": {"content": "No tool", "tool_calls": []}}, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=fake):
            with self.assertRaisesRegex(RuntimeError, "required tool"):
                self.provider.generate_chat(
                    messages=self.messages, tools=self.tools, tool_choice="required")

    def test_none_tool_choice_rejects_returned_tool_calls(self):
        fake = FakeOpener({"message": {"content": "", "tool_calls": [{
            "function": {"name": "lookup", "arguments": {"key": "value"}}
        }]}}, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=fake):
            with self.assertRaisesRegex(RuntimeError, "tool_choice was none"):
                self.provider.generate_chat(
                    messages=self.messages, tools=self.tools, tool_choice="none")

    def test_rejects_unadvertised_tool_names(self):
        fake = FakeOpener({"message": {"content": "", "tool_calls": [{
            "function": {"name": "delete_everything", "arguments": {}}
        }]}}, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=fake):
            with self.assertRaisesRegex(RuntimeError, "unrecognized"):
                self.provider.generate_chat(messages=self.messages, tools=self.tools)

    def test_rejects_unhashable_tool_names_in_chat_and_stream(self):
        payload = {"message": {"content": "", "tool_calls": [{
            "function": {"name": ["lookup"], "arguments": {}}
        }]}}
        fake = FakeOpener(payload, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=fake):
            with self.assertRaisesRegex(RuntimeError, "unrecognized"):
                self.provider.generate_chat(messages=self.messages, tools=self.tools)
        stream = FakeNDJSONOpener([
            json.dumps({**payload, "done": True}) + "\n"
        ], self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=stream):
            with self.assertRaisesRegex(RuntimeError, "unrecognized"):
                list(self.provider.generate_chat_stream(messages=self.messages, tools=self.tools))

    def test_rejects_malformed_tool_arguments(self):
        fake = FakeOpener({"message": {"content": "", "tool_calls": [{
            "function": {"name": "lookup", "arguments": "not-an-object"}
        }]}}, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=fake):
            with self.assertRaisesRegex(RuntimeError, "malformed tool arguments"):
                self.provider.generate_chat(messages=self.messages, tools=self.tools)



    def test_native_ndjson_stream_emits_text_deltas_and_completion(self):
        chunks = [
            {"message": {"content": "Hello "}, "done": False},
            {"message": {"content": "from Yuki"}, "done": False},
            {"message": {"content": ""}, "done": True, "done_reason": "stop"},
        ]
        lines = [json.dumps(chunk) + "\n" for chunk in chunks]
        opener = FakeNDJSONOpener(lines, self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=opener):
            events = list(self.provider.generate_chat_stream(messages=self.messages, tools=self.tools))
        self.assertEqual(events[:2], [
            {"type": "text_delta", "text": "Hello "},
            {"type": "text_delta", "text": "from Yuki"},
        ])
        self.assertEqual(events[-1]["response"]["text"], "Hello from Yuki")
        self.assertTrue(json.loads(self.requests[0][0].data)["stream"])
        self.assertEqual(self.requests[0][0].get_header("Accept"), "application/x-ndjson")

    def test_native_ndjson_stream_normalizes_guarded_tool_proposals(self):
        chunks = [
            {"message": {"content": "Checking", "tool_calls": []}, "done": False},
            {"message": {"content": "", "tool_calls": [{
                "function": {"name": "lookup", "arguments": {"key": "value"}}
            }]}, "done": True, "done_reason": "tool_calls"},
        ]
        opener = FakeNDJSONOpener([json.dumps(chunk) + "\n" for chunk in chunks], self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=opener):
            events = list(self.provider.generate_chat_stream(messages=self.messages, tools=self.tools))
        self.assertEqual(events[-1]["response"]["tool_calls"]["tool_calls"], [{
            "id": "ollama_1", "name": "lookup", "arguments": {"key": "value"}
        }])

    def test_native_ndjson_stream_rejects_missing_done_and_unadvertised_tool(self):
        missing_done = FakeNDJSONOpener([
            json.dumps({"message": {"content": "partial"}, "done": False}) + "\n"
        ], self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=missing_done):
            with self.assertRaisesRegex(RuntimeError, "final done"):
                list(self.provider.generate_chat_stream(messages=self.messages, tools=self.tools))
        bad = FakeNDJSONOpener([
            json.dumps({"message": {"tool_calls": [{
                "function": {"name": "unknown", "arguments": {}}
            }]}, "done": True}) + "\n"
        ], self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=bad):
            with self.assertRaisesRegex(RuntimeError, "unrecognized"):
                list(self.provider.generate_chat_stream(messages=self.messages, tools=self.tools))

    def test_closing_consumer_closes_underlying_ndjson_response(self):
        opener = FakeNDJSONOpener([
            json.dumps({"message": {"content": "first"}, "done": False}) + "\n",
            json.dumps({"message": {"content": "second"}, "done": False}) + "\n",
        ], self.requests)
        with patch("providers.ollama.urllib.request.build_opener", return_value=opener):
            stream = self.provider.generate_chat_stream(messages=self.messages, tools=self.tools)
            self.assertEqual(next(stream), {"type": "text_delta", "text": "first"})
            stream.close()
        self.assertTrue(opener.response.closed)
        self.assertEqual(self.requests[0][1], self.provider.timeout)

if __name__ == "__main__":
    unittest.main()
