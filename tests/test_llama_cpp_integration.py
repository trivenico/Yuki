import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory

from providers.factory import create_provider
from providers.llama_cpp import LlamaCppProvider
from core.config import load_config
from core.provider_readiness import build_provider_readiness
from core.resource_profile import ResourceProfile


class LlamaCppIntegrationTests(unittest.TestCase):
    def test_factory_selects_llama_cpp_without_downloading_or_starting_a_server(self):
        provider = create_provider(
            {"provider": "llama_cpp", "llama_cpp_model": "served-model"},
            environ={},
            resource_profile_builder=lambda: ResourceProfile(
                "standard", 16 * 1024**3, True, 8, 4096, 8, True, "test"
            ),
        )
        self.assertIsInstance(provider, LlamaCppProvider)
        self.assertEqual(provider.model, "served-model")
        self.assertEqual(provider.base_url, "http://127.0.0.1:8080/v1")

    def test_factory_requires_explicit_model(self):
        with self.assertRaisesRegex(ValueError, "llama_cpp_model"):
            create_provider({"provider": "llama_cpp"}, environ={})

    def test_factory_applies_local_resource_admission(self):
        with self.assertRaisesRegex(ValueError, "resource profile"):
            create_provider(
                {"provider": "llama_cpp", "llama_cpp_model": "served-model"},
                environ={},
                resource_profile_builder=lambda: ResourceProfile(
                    "micro", 512 * 1024**2, False, 0, 512, 1, False, "test"
                ),
            )

    def test_provider_rejects_non_loopback_or_unsafe_endpoints(self):
        for endpoint in (
            "http://localhost:8080/v1",
            "http://192.168.1.20:8080/v1",
            "https://127.0.0.1:8080/v1",
            "http://127.0.0.1:8080/v1?token=secret",
            "http://user:pass@127.0.0.1:8080/v1",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(ValueError):
                    LlamaCppProvider("served-model", base_url=endpoint)

    def test_chat_tool_calls_are_normalized_for_yuki_guarded_protocol(self):
        provider = LlamaCppProvider("served-model")
        provider._request = lambda *_args, **_kwargs: {"choices": [{
            "message": {"content": "", "tool_calls": [{
                "id": "call-1", "type": "function",
                "function": {"name": "echo", "arguments": "{\\"value\\":\\"hello\\"}"},
            }]},
            "finish_reason": "tool_calls",
        }]}
        tools = [{"type": "function", "function": {
            "name": "echo", "description": "Echo",
            "parameters": {"type": "object", "properties": {"value": {"type": "string"}}},
        }}]
        result = provider.generate_chat(
            messages=[{"role": "user", "content": "hello"}], tools=tools,
        )
        self.assertEqual(result["tool_calls"]["tool_calls"][0]["name"], "echo")
        self.assertEqual(result["tool_calls"]["tool_calls"][0]["arguments"], {"value": "hello"})

    def test_readiness_does_not_claim_server_or_inference_verified(self):
        result = build_provider_readiness(
            {"provider": "llama_cpp", "llama_cpp_model": "served-model",
             "llama_cpp_base_url": "http://127.0.0.1:8080/v1"},
            environ={},
        )
        self.assertEqual(result["status"], "configured")
        self.assertFalse(result["verified"])
        self.assertIn("not verified", result["detail"])

    def test_readiness_rejects_non_loopback_endpoint(self):
        result = build_provider_readiness(
            {"provider": "llama_cpp", "llama_cpp_model": "served-model",
             "llama_cpp_base_url": "http://example.com:8080/v1"},
            environ={},
        )
        self.assertEqual(result["status"], "needs_setup")
        self.assertFalse(result["verified"])

    def test_config_loads_llama_cpp_model_and_endpoint(self):
        from pathlib import Path
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(
                "provider: llama_cpp\\nllama_cpp_model: served-model\\n"
                "llama_cpp_base_url: http://127.0.0.1:9090/v1\\n"
                "workspace: ./workspace\\n",
                encoding="utf-8",
            )
            with patch.dict("os.environ", {}, clear=True):
                config = load_config(path=path)
        self.assertEqual(config["provider"], "llama_cpp")
        self.assertEqual(config["llama_cpp_model"], "served-model")
        self.assertEqual(config["llama_cpp_base_url"], "http://127.0.0.1:9090/v1")

    def test_config_rejects_remote_llama_cpp_endpoint(self):
        from pathlib import Path
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(
                "provider: llama_cpp\\nllama_cpp_model: served-model\\n"
                "llama_cpp_base_url: http://example.com:8080/v1\\n"
                "workspace: ./workspace\\n",
                encoding="utf-8",
            )
            with patch.dict("os.environ", {}, clear=True):
                with self.assertRaisesRegex(RuntimeError, "literal loopback IP"):
                    load_config(path=path)

    def test_config_requires_model_when_selected(self):
        with patch.dict("os.environ", {"YUKI_PROVIDER": "llama_cpp"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "llama_cpp_model"):
                load_config(path=_write_temp_config())


def _write_temp_config():
    import tempfile
    from pathlib import Path
    # A stable test-owned path; caller removes it through the temp directory
    # lifecycle in the config-specific tests. This helper uses a minimal
    # repository-independent path for the single assertion above.
    directory = tempfile.mkdtemp(prefix="yuki-llama-config-")
    path = Path(directory) / "config.yaml"
    path.write_text("workspace: ./workspace\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    unittest.main()
