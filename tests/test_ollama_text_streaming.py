"""Regression tests for bounded, cancellable Ollama text generation streams."""
import io
import unittest
from unittest.mock import patch

from providers.ollama import OllamaProvider


class FakeResponse:
    def __init__(self, *lines):
        self.stream = io.BytesIO(b"".join(lines))
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def readline(self, size=-1):
        return self.stream.readline(size)

    def close(self):
        self.closed = True


class OllamaTextStreamingTests(unittest.TestCase):
    def setUp(self):
        self.provider = OllamaProvider(model="test-model", timeout=2)

    @patch("providers.ollama.urllib.request.build_opener")
    def test_stream_yields_deltas_and_closes_on_completion(self, build_opener):
        response = FakeResponse(
            b'{"response":"Hello ","done":false}\n',
            b'{"response":"Yuki","done":true}\n',
        )
        opener = build_opener.return_value
        opener.open.return_value = response

        self.assertEqual(list(self.provider.stream("hello")), ["Hello ", "Yuki"])
        self.assertTrue(response.closed)
        request = opener.open.call_args.args[0]
        self.assertIn(b'"stream": true', request.data)
        self.assertEqual(request.get_header("Accept"), "application/x-ndjson")

    @patch("providers.ollama.urllib.request.build_opener")
    def test_non_object_event_is_rejected(self, build_opener):
        build_opener.return_value.open.return_value = FakeResponse(b'[]\n')
        with self.assertRaisesRegex(RuntimeError, "invalid streaming event"):
            list(self.provider.stream("hello"))

    @patch("providers.ollama.urllib.request.build_opener")
    def test_non_boolean_completion_marker_is_rejected(self, build_opener):
        build_opener.return_value.open.return_value = FakeResponse(
            b'{"response":"partial","done":"true"}\n'
        )
        with self.assertRaisesRegex(RuntimeError, "invalid completion marker"):
            list(self.provider.stream("hello"))

    @patch("providers.ollama.urllib.request.build_opener")
    def test_invalid_completion_reason_is_rejected(self, build_opener):
        build_opener.return_value.open.return_value = FakeResponse(
            b'{"message":{"content":"ok"},"done":true,"done_reason":{"unexpected":true}}\n'
        )
        with self.assertRaisesRegex(RuntimeError, "invalid completion reason"):
            list(self.provider.generate_chat_stream(
                messages=[{"role": "user", "content": "hello"}], tools=[]
            ))

    @patch("providers.ollama.urllib.request.build_opener")
    def test_truncated_stream_fails_and_closes(self, build_opener):
        response = FakeResponse(b'{"response":"partial","done":false}\n')
        build_opener.return_value.open.return_value = response
        with self.assertRaisesRegex(RuntimeError, "before its final done"):
            list(self.provider.stream("hello"))
        self.assertTrue(response.closed)

    @patch("providers.ollama.urllib.request.build_opener")
    def test_invalid_event_fails(self, build_opener):
        build_opener.return_value.open.return_value = FakeResponse(b"not-json\n")
        with self.assertRaisesRegex(RuntimeError, "malformed streaming event"):
            list(self.provider.stream("hello"))

    @patch("providers.ollama.urllib.request.build_opener")
    def test_generator_close_closes_transport(self, build_opener):
        response = FakeResponse(
            b'{"response":"first","done":false}\n',
            b'{"response":"second","done":true}\n',
        )
        build_opener.return_value.open.return_value = response
        iterator = self.provider.stream("hello")
        self.assertEqual(next(iterator), "first")
        iterator.close()
        self.assertTrue(response.closed)

    @patch("providers.ollama.urllib.request.build_opener")
    def test_provider_error_fails_closed(self, build_opener):
        build_opener.return_value.open.return_value = FakeResponse(
            b'{"error":"model unavailable","done":true}\n'
        )
        with self.assertRaisesRegex(RuntimeError, "generation error"):
            list(self.provider.stream("hello"))

    @patch("providers.ollama.urllib.request.build_opener")
    def test_event_line_is_bounded(self, build_opener):
        build_opener.return_value.open.return_value = FakeResponse(
            b'{"response":"' + b"x" * 65_540 + b'","done":false}\n'
        )
        with self.assertRaisesRegex(RuntimeError, "response limit"):
            list(self.provider.stream("hello"))

    @patch("providers.ollama.urllib.request.build_opener")
    def test_total_generated_text_is_bounded(self, build_opener):
        build_opener.return_value.open.return_value = FakeResponse(
            b'{"response":"' + b"x" * 24_001 + b'","done":true}\n'
        )
        with self.assertRaisesRegex(RuntimeError, "text limit"):
            list(self.provider.stream("hello"))

    def test_empty_prompt_rejected(self):
        with self.assertRaisesRegex(ValueError, "non-empty"):
            list(self.provider.stream(" "))


if __name__ == "__main__":
    unittest.main()
