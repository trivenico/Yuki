import json
import unittest
from unittest.mock import patch

from providers.ollama import OllamaProvider


class OllamaEmbeddingTests(unittest.TestCase):
    def setUp(self):
        self.provider = OllamaProvider(model="nomic-embed-text")

    def _response(self, payload):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, limit):
                return json.dumps(payload).encode("utf-8")
        return Response()

    @patch("providers.ollama.urllib.request.build_opener")
    def test_returns_validated_embedding_vectors(self, build_opener):
        opener = build_opener.return_value
        opener.open.return_value = self._response({"embeddings": [[0.1, 0.2], [0.3, 0.4]]})
        result = self.provider.generate_embeddings(inputs=["first note", "second note"])
        self.assertEqual(result, [[0.1, 0.2], [0.3, 0.4]])
        request = opener.open.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/api/embed"))
        self.assertEqual(json.loads(request.data)["input"], ["first note", "second note"])

    @patch("providers.ollama.urllib.request.build_opener")
    def test_uses_dedicated_embedding_model(self, build_opener):
        provider = OllamaProvider(model="qwen3:8b", embedding_model="nomic-embed-text")
        build_opener.return_value.open.return_value = self._response({"embeddings": [[0.1, 0.2]]})
        provider.generate_embeddings(inputs=["memory note"])
        request = build_opener.return_value.open.call_args.args[0]
        self.assertEqual(json.loads(request.data)["model"], "nomic-embed-text")

    def test_rejects_invalid_embedding_model(self):
        for value in ("", " " , "x" * 121, 42):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    OllamaProvider(model="qwen3:8b", embedding_model=value)

    def test_rejects_invalid_input_bounds(self):
        for inputs in ([], [" "], ["x" * 8001], ["a"] * 65, ["a" * 8000] * 13):
            with self.subTest(size=len(inputs)):
                with self.assertRaises(ValueError):
                    self.provider.generate_embeddings(inputs=inputs)

    @patch("providers.ollama.urllib.request.build_opener")
    def test_rejects_mismatched_vector_count(self, build_opener):
        build_opener.return_value.open.return_value = self._response({"embeddings": [[0.1]]})
        with self.assertRaisesRegex(RuntimeError, "invalid number"):
            self.provider.generate_embeddings(inputs=["one", "two"])

    @patch("providers.ollama.urllib.request.build_opener")
    def test_rejects_inconsistent_dimensions_and_non_finite_values(self, build_opener):
        opener = build_opener.return_value
        for payload in (
            {"embeddings": [[0.1, 0.2], [0.3]]},
            {"embeddings": [[0.1, float("nan")]]},
            {"embeddings": [[True, 0.2]]},
            {"embeddings": [[]]},
        ):
            with self.subTest(payload=payload):
                opener.open.return_value = self._response(payload)
                with self.assertRaises(RuntimeError):
                    self.provider.generate_embeddings(inputs=["one"] if len(payload["embeddings"]) == 1 else ["one", "two"])

    @patch("providers.ollama.urllib.request.build_opener")
    def test_rejects_oversized_response(self, build_opener):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, limit): return b"x" * 2_000_001
        build_opener.return_value.open.return_value = Response()
        with self.assertRaisesRegex(RuntimeError, "exceeded"):
            self.provider.generate_embeddings(inputs=["one"])


if __name__ == "__main__":
    unittest.main()
