import json
import os
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from providers.hybrid import HybridProvider
from providers.ollama import OllamaProvider
from providers.openai_compatible import OpenAICompatibleProvider


class FakeProvider:
    def __init__(self, value="ok", available=True):
        self.value = value
        self.available = available
        self.calls = []

    def is_available(self):
        return self.available

    def generate(self, prompt):
        self.calls.append(prompt)
        return self.value


class Response:
    def __init__(self, body):
        self.body = body
        self.offset = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self.body) - self.offset
        chunk = self.body[self.offset:self.offset + size]
        self.offset += len(chunk)
        return chunk


class StreamSocket:
    def __init__(self):
        self.timeouts = []

    def settimeout(self, value):
        self.timeouts.append(value)


class StreamResponse(Response):
    def __init__(self, lines, sock, *, on_read=None):
        self.lines = list(lines)
        self.fp = SimpleNamespace(raw=SimpleNamespace(_sock=sock))
        self.on_read = on_read

    def readline(self, size=-1):
        if self.on_read is not None:
            self.on_read()
        return self.lines.pop(0) if self.lines else b""


class HybridProviderTests(unittest.TestCase):
    def test_defaults_and_compatibility_task_routes_stay_local(self):
        local, cloud = FakeProvider("local"), FakeProvider("cloud")
        router = HybridProvider(local, cloud, cloud_tasks={"summarize_public_page"})
        self.assertEqual(router.generate("private notes"), "local")
        self.assertEqual(router.generate_for("summarize_public_page", "public text"), "local")
        self.assertEqual(local.calls, ["private notes", "public text"])
        self.assertEqual(cloud.calls, [])

    def test_never_falls_back_to_cloud_when_local_is_unavailable(self):
        local, cloud = FakeProvider(available=False), FakeProvider()
        router = HybridProvider(local, cloud, cloud_tasks={"cloud_task"})
        with self.assertRaisesRegex(RuntimeError, "fallback is disabled"):
            router.generate_for("private_task", "private")
        self.assertEqual(cloud.calls, [])

    def test_compatibility_task_route_stays_local_without_cloud_provider(self):
        local = FakeProvider("local-only")
        router = HybridProvider(local, None, cloud_tasks={"cloud_task"})
        self.assertEqual(router.generate_for("cloud_task", "text"), "local-only")
        self.assertEqual(local.calls, ["text"])

    def test_rejects_insecure_cloud_endpoint_and_remote_plain_http_local_endpoint(self):
        with self.assertRaises(ValueError):
            OpenAICompatibleProvider("model", base_url="http://example.com/v1")
        with self.assertRaises(ValueError):
            OllamaProvider("http://example.com:11434", "model")

    def test_ollama_parses_response_and_bounds_request(self):
        provider = OllamaProvider(model="local-model")
        with patch("providers.ollama.urllib.request.build_opener") as mocked_builder:
            mocked_builder.return_value.open.return_value = Response(
                json.dumps({"response": "hello"}).encode()
            )
            self.assertEqual(provider.generate("hi"), "hello")
        request = mocked_builder.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/generate")
        self.assertEqual(json.loads(request.data)["prompt"], "hi")

    def test_ollama_availability_requires_installed_model(self):
        provider = OllamaProvider(model="local-model")
        with patch("providers.ollama.urllib.request.build_opener") as mocked_builder:
            mocked_builder.return_value.open.return_value = Response(
                json.dumps({"models": [{"name": "local-model:latest"}]}).encode()
            )
            self.assertTrue(provider.is_available())
        with patch("providers.ollama.urllib.request.build_opener") as mocked_builder:
            mocked_builder.return_value.open.return_value = Response(
                json.dumps({"models": [{"name": "different-model:latest"}]}).encode()
            )
            self.assertFalse(provider.is_available())
        with patch("providers.ollama.urllib.request.build_opener") as mocked_builder:
            mocked_builder.return_value.open.side_effect = OSError("offline")
            self.assertFalse(provider.is_available())

    def test_ollama_nonstreaming_chat_applies_deadline_to_socket_read(self):
        provider = OllamaProvider(model="local-model", timeout=30)
        sock = StreamSocket()
        clock = [100.0]
        body = json.dumps({"message": {"content": "late", "tool_calls": []}}).encode()

        class DeadlineResponse(Response):
            def __init__(self, payload):
                super().__init__(payload)
                self.fp = SimpleNamespace(raw=SimpleNamespace(_sock=sock))

            def read(self, size=-1):
                chunk = super().read(size)
                clock[0] = 105.0
                return chunk

        with patch("providers.ollama.time.monotonic", side_effect=lambda: clock[0]):
            with patch("providers.ollama.urllib.request.build_opener") as builder:
                builder.return_value.open.return_value = DeadlineResponse(body)
                with self.assertRaisesRegex(TimeoutError, "deadline"):
                    provider.generate_chat(
                        messages=[{"role": "user", "content": "hi"}],
                        tools=[], tool_choice="none", deadline_monotonic=104.0,
                    )
        self.assertEqual(len(sock.timeouts), 1)
        self.assertLessEqual(sock.timeouts[0], 4.0)

    def test_ollama_nonstreaming_chat_rejects_deadline_without_socket_timeout_support(self):
        provider = OllamaProvider(model="local-model")
        response = Response(b"{}")
        response.fp = SimpleNamespace(raw=SimpleNamespace(_sock=object()))
        with patch("providers.ollama.urllib.request.build_opener") as builder:
            builder.return_value.open.return_value = response
            with self.assertRaisesRegex(TimeoutError, "transport_unsupported"):
                provider.generate_chat(
                    messages=[{"role": "user", "content": "hi"}],
                    tools=[], tool_choice="none", deadline_monotonic=9999999999.0,
                )

    def test_ollama_stream_applies_deadline_to_each_socket_read(self):
        provider = OllamaProvider(model="local-model", timeout=30)
        sock = StreamSocket()
        clock = [100.0]
        body = json.dumps({"message": {"content": "partial"}, "done": False}).encode() + b"\\n"
        # The clock advances after the worker has applied the socket timeout,
        # simulating a read that consumes the remaining execution budget.
        response = StreamResponse(
            [body], sock, on_read=lambda: clock.__setitem__(0, 105.0),
        )

        with patch("providers.ollama.time.monotonic", side_effect=lambda: clock[0]):
            with patch("providers.ollama.urllib.request.build_opener") as builder:
                builder.return_value.open.return_value = response
                stream = provider.generate_chat_stream(
                    messages=[{"role": "user", "content": "hi"}],
                    tools=[], tool_choice="none", deadline_monotonic=104.0,
                )
                with self.assertRaisesRegex(TimeoutError, "deadline"):
                    next(stream)
        self.assertEqual(len(sock.timeouts), 1)
        self.assertLessEqual(sock.timeouts[0], 4.0)

    def test_ollama_stream_rejects_deadline_without_socket_timeout_support(self):
        provider = OllamaProvider(model="local-model")
        response = Response(b"")
        response.fp = SimpleNamespace(raw=SimpleNamespace(_sock=object()))
        with patch("providers.ollama.urllib.request.build_opener") as builder:
            builder.return_value.open.return_value = response
            stream = provider.generate_chat_stream(
                messages=[{"role": "user", "content": "hi"}],
                tools=[], tool_choice="none", deadline_monotonic=9999999999.0,
            )
            with self.assertRaisesRegex(TimeoutError, "transport_unsupported"):
                next(stream)

    def test_cloud_provider_uses_env_key_and_parses_response(self):
        provider = OpenAICompatibleProvider("cloud-model")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-secret"}):
            with patch("urllib.request.build_opener") as mocked_builder:
                mocked_builder.return_value.open.return_value = Response(
                    json.dumps({"choices": [{"message": {"content": "answer"}}]}).encode()
                )
                self.assertTrue(provider.is_available())
                self.assertEqual(provider.generate("question"), "answer")
        request = mocked_builder.return_value.open.call_args.args[0]
        self.assertIn("Bearer test-secret", request.get_header("Authorization"))
        self.assertEqual(mocked_builder.return_value.open.call_args.kwargs["timeout"], provider.timeout)

    def test_cloud_provider_missing_key_fails_closed(self):
        provider = OpenAICompatibleProvider("cloud-model", api_key_env="YUKI_TEST_MISSING_KEY")
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(provider.is_available())
            with self.assertRaisesRegex(RuntimeError, "not configured"):
                provider.generate("question")


if __name__ == "__main__":
    unittest.main()
