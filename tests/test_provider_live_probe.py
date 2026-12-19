import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from providers.openai_compatible import OpenAICompatibleProvider
from providers.runtime_manager import ProviderRuntimeManager


class _Response:
    def __init__(self, payload):
        self.payload = payload
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return False
    def read(self, limit):
        return self.payload[:limit]


class ProviderLiveProbeTests(unittest.TestCase):
    def test_openai_probe_uses_authenticated_read_only_models_endpoint(self):
        provider = OpenAICompatibleProvider(
            "gpt-4.1-mini", environ={"OPENAI_API_KEY": "test-secret"}, timeout=45,
        )
        with patch("urllib.request.build_opener") as build_opener:
            opener = build_opener.return_value
            opener.open.return_value = _Response(
                json.dumps({"data": [{"id": "gpt-4.1-mini"}]}).encode()
            )
            self.assertTrue(provider.probe())
        build_opener.assert_called_once()
        request = opener.open.call_args.args[0]
        timeout = opener.open.call_args.kwargs.get("timeout")
        self.assertEqual(request.full_url, "https://api.openai.com/v1/models")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-secret")
        self.assertIsNotNone(timeout)
        self.assertLessEqual(timeout, 5)

    def test_openai_probe_fails_closed_without_credentials_or_valid_payload(self):
        missing_key = OpenAICompatibleProvider("gpt-4.1-mini", environ={})
        with patch("urllib.request.build_opener") as opener:
            self.assertFalse(missing_key.probe())
            opener.assert_not_called()

        provider = OpenAICompatibleProvider(
            "gpt-4.1-mini", environ={"OPENAI_API_KEY": "test-secret"},
        )
        with patch("urllib.request.build_opener") as build_opener:
            build_opener.return_value.open.return_value = _Response(b'{"unexpected":[]}')
            self.assertFalse(provider.probe())

    def test_selected_adapter_requires_live_probe_and_tracks_switches(self):
        class Provider:
            def __init__(self, healthy):
                self.healthy = healthy
                self.probes = 0
            def probe(self):
                self.probes += 1
                return self.healthy
            def generate(self, prompt):
                return prompt

        with tempfile.TemporaryDirectory() as directory:
            first = Provider(False)
            second = Provider(True)
            config = {"provider": "openai"}
            manager = ProviderRuntimeManager(
                config, SimpleNamespace(provider=first),
                Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: second,
                catalog_factory=lambda **_kwargs: [
                    {"name": "openai", "implemented": True, "ready": True, "privacy": "cloud_provider"},
                    {"name": "ollama", "implemented": True, "ready": True, "privacy": "local_runtime"},
                ],
            )
            selected = manager.create_selected_adapter(allow_cloud=True)
            self.assertFalse(selected.is_available())
            self.assertEqual(first.probes, 1)
            manager.select("ollama")
            self.assertTrue(selected.is_available())
            self.assertEqual(second.probes, 1)
            manager.close()
            self.assertFalse(selected.is_available())


if __name__ == "__main__":
    unittest.main()
