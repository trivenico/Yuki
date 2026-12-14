import unittest
from functools import partial

from providers.factory import create_provider
from providers.gemini_cli import GeminiCLIProvider
from providers.hybrid import HybridProvider
from providers.openai_compatible import OpenAICompatibleProvider
from providers.ollama import OllamaProvider
from providers.llama_cpp import LlamaCppProvider
from providers.offline import OfflineProvider
from core.resource_profile import ResourceProfile, build_resource_profile


class ProviderFactoryTests(unittest.TestCase):
    def test_explicit_offline_provider_is_deterministic_and_model_free(self):
        provider = create_provider({"provider": "offline"}, environ={})
        self.assertIsInstance(provider, OfflineProvider)
        self.assertTrue(provider.is_available())
        self.assertIn("deterministic offline mode", provider.generate("what can you do?"))
        response = provider.generate_chat(
            messages=[{"role": "user", "content": "hello"}],
            tools=[], tool_choice="none",
        )
        self.assertIn("Hello", response["text"])
        self.assertEqual(response["tool_calls"], {"tool_calls": []})

    def test_offline_provider_rejects_tool_execution(self):
        provider = create_provider({"provider": "offline"}, environ={})
        with self.assertRaisesRegex(ValueError, "does not execute"):
            provider.generate_chat(
                messages=[{"role": "user", "content": "run this"}],
                tools=[{"name": "shell"}],
            )

    def test_micro_profile_blocks_loopback_and_hybrid_local_models(self):
        micro = partial(build_resource_profile, 512 * 1024 ** 2)
        for config in (
            {"provider": "ollama", "ollama_model": "local-model"},
            {"provider": "ollama", "ollama_model": "local-model",
             "ollama_base_url": "http://[::1]:11434"},
            {"provider": "hybrid", "ollama_model": "local-model"},
        ):
            with self.subTest(config=config):
                with self.assertRaisesRegex(ValueError, "disabled by the 'micro' resource profile"):
                    create_provider(config, environ={}, resource_profile_builder=micro)

    def test_micro_profile_allows_explicit_remote_ollama_endpoint(self):
        micro = partial(build_resource_profile, 512 * 1024 ** 2)
        provider = create_provider(
            {"provider": "ollama", "ollama_model": "remote-model",
             "ollama_base_url": "https://inference.example.net:11434"},
            environ={}, resource_profile_builder=micro,
        )
        self.assertIsInstance(provider, OllamaProvider)

    def test_offline_provider_remains_available_in_micro_profile(self):
        micro = partial(build_resource_profile, 512 * 1024 ** 2)
        provider = create_provider(
            {"provider": "offline"}, environ={}, resource_profile_builder=micro,
        )
        self.assertIsInstance(provider, OfflineProvider)

    def test_unknown_memory_profile_blocks_loopback_model_provider(self):
        unknown_profile = ResourceProfile(
            "unknown", None, False, 0, 512, 1, False, "test fixture"
        )
        def unknown():
            return unknown_profile
        with self.assertRaisesRegex(ValueError, "resource profile"):
            create_provider(
                {"provider": "ollama", "ollama_model": "local-model"},
                environ={}, resource_profile_builder=unknown,
            )

    def test_default_factory_uses_real_openai_provider(self):
        self.assertIsInstance(create_provider({}), OpenAICompatibleProvider)

    def test_local_provider_requires_model_configuration(self):
        with self.assertRaisesRegex(ValueError, "model"):
            create_provider({"provider": "ollama", "ollama_model": ""})

    def test_gemini_provider_is_constructible_without_cli_installation(self):
        provider = create_provider({"provider": "gemini"}, environ={})
        self.assertIsInstance(provider, GeminiCLIProvider)
        self.assertFalse(provider.is_available())

    def test_hybrid_routes_to_local_without_explicit_cloud_tasks(self):
        provider = create_provider(
            {"provider": "hybrid", "ollama_model": "local-model"},
            environ={},
        )
        self.assertIsInstance(provider, HybridProvider)
        self.assertIsInstance(provider.local_provider, OllamaProvider)
        self.assertIsNone(provider.cloud_provider)
        self.assertEqual(provider.cloud_tasks, frozenset())

    def test_openai_factory_uses_configured_model_and_timeout(self):
        provider = create_provider(
            {"openai_model": "configured-model", "provider_timeout_seconds": 23},
            environ={},
        )
        self.assertEqual(provider.model, "configured-model")
        self.assertEqual(provider.timeout, 23)

    def test_openai_timeout_environment_override_is_validated(self):
        provider = create_provider({}, environ={"YUKI_PROVIDER_TIMEOUT_SECONDS": "12.5"})
        self.assertEqual(provider.timeout, 12.5)
        with self.assertRaisesRegex(ValueError, "YUKI_PROVIDER_TIMEOUT_SECONDS"):
            create_provider({}, environ={"YUKI_PROVIDER_TIMEOUT_SECONDS": "not-a-number"})
        with self.assertRaisesRegex(ValueError, "Timeout"):
            create_provider({}, environ={"YUKI_PROVIDER_TIMEOUT_SECONDS": "121"})

    def test_timeout_is_shared_by_gemini_ollama_and_hybrid_adapters(self):
        gemini = create_provider(
            {"provider": "gemini", "provider_timeout_seconds": 17}, environ={}
        )
        self.assertEqual(gemini.timeout, 17)
        ollama = create_provider(
            {"provider": "ollama", "ollama_model": "local-model",
             "provider_timeout_seconds": 18}, environ={}
        )
        self.assertEqual(ollama.timeout, 18)
        hybrid = create_provider(
            {"provider": "hybrid", "ollama_model": "local-model",
             "provider_timeout_seconds": 19}, environ={}
        )
        self.assertEqual(hybrid.local_provider.timeout, 19)


    def test_llama_cpp_provider_is_explicit_and_loopback_only(self):
        provider = create_provider(
            {"provider": "llama_cpp", "llama_cpp_model": "bonsai-local"},
            environ={},
            resource_profile_builder=partial(build_resource_profile, 8 * 1024 ** 3),
        )
        self.assertIsInstance(provider, LlamaCppProvider)
        self.assertEqual(provider.base_url, "http://127.0.0.1:8080/v1")
        for endpoint in (
            "https://127.0.0.1:8080/v1",
            "http://inference.example.net:8080/v1",
            "http://127.0.0.1:8080/v1?redirect=https://example.com",
            "http://user:pass@127.0.0.1:8080/v1",
            "http://127.0.0.1:8080/admin",
            "http://127.0.0.1:0/v1",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(ValueError):
                    LlamaCppProvider("bonsai-local", base_url=endpoint)

    def test_micro_and_unknown_profiles_block_llama_cpp_before_construction(self):
        micro = partial(build_resource_profile, 512 * 1024 ** 2)
        unknown = ResourceProfile("unknown", None, False, 0, 512, 1, False, "test fixture")
        for builder in (micro, lambda: unknown):
            with self.assertRaisesRegex(ValueError, "resource profile"):
                create_provider(
                    {"provider": "llama_cpp", "llama_cpp_model": "bonsai-local"},
                    environ={}, resource_profile_builder=builder,
                )

    def test_llama_cpp_requires_explicit_model_name(self):
        with self.assertRaisesRegex(ValueError, "llama.cpp model"):
            create_provider(
                {"provider": "llama_cpp"}, environ={},
                resource_profile_builder=partial(build_resource_profile, 8 * 1024 ** 3),
            )

    def test_llama_cpp_normalizes_only_advertised_tool_proposals(self):
        provider = LlamaCppProvider("test-model")
        provider._request = lambda path, payload=None, limit=2_000_000: {
            "choices": [{"message": {
                "content": "working",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": "{\\"query\\": \\"status\\"}"},
                }],
            }, "finish_reason": "tool_calls"}]
        }
        response = provider.generate_chat(
            messages=[{"role": "user", "content": "check status"}],
            tools=[{"type": "function", "function": {
                "name": "lookup", "description": "Look up status",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            }}],
        )
        self.assertEqual(response["tool_calls"]["tool_calls"][0]["name"], "lookup")
        self.assertEqual(response["tool_calls"]["tool_calls"][0]["arguments"], {"query": "status"})

    def test_llama_cpp_rejects_unadvertised_tool_proposals(self):
        provider = LlamaCppProvider("test-model")
        provider._request = lambda path, payload=None, limit=2_000_000: {
            "choices": [{"message": {"content": "", "tool_calls": [{
                "id": "call_1", "function": {"name": "shell", "arguments": "{}"}
            }]}}]
        }
        with self.assertRaisesRegex(RuntimeError, "unrecognized tool"):
            provider.generate_chat(
                messages=[{"role": "user", "content": "do it"}],
                tools=[{"type": "function", "function": {
                    "name": "lookup", "description": "",
                    "parameters": {"type": "object"},
                }}],
            )

    def test_unknown_provider_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "provider must be one of"):
            create_provider({"provider": "automatic-cloud-fallback"})


if __name__ == "__main__":
    unittest.main()
