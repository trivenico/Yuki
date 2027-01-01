import unittest
from unittest.mock import patch

from providers.factory import create_provider
from providers.gemini_cli import GeminiCLIProvider
from providers.hybrid import HybridProvider
from providers.mock import MockProvider
from providers.openai_compatible import OpenAICompatibleProvider
from providers.ollama import OllamaProvider
from providers.llama_cpp import LlamaCppProvider
from providers.offline import OfflineProvider
from core.resource_profile import ResourceProfile, build_resource_profile


class ProviderFactoryTests(unittest.TestCase):
    def test_default_factory_uses_real_openai_provider(self):
        self.assertIsInstance(create_provider({}), OpenAICompatibleProvider)

    def test_offline_provider_is_available_without_model_or_network(self):
        provider = create_provider({"provider": "offline"}, environ={})
        self.assertIsInstance(provider, OfflineProvider)
        self.assertTrue(provider.is_available())
        self.assertIn("deterministic offline mode", provider.generate("hello").lower())

    def test_local_provider_requires_model_configuration(self):
        with self.assertRaisesRegex(ValueError, "model"):
            create_provider({"provider": "ollama", "ollama_model": ""})

    def test_micro_and_unknown_profiles_block_host_local_model_providers(self):
        micro = lambda: build_resource_profile(512 * 1024 ** 2)
        unknown = lambda: ResourceProfile(
            "unknown", None, False, 0, 512, 1, False, "test fixture"
        )
        configs = (
            {"provider": "ollama", "ollama_model": "local-model"},
            {"provider": "ollama", "ollama_model": "local-model",
             "ollama_base_url": "http://[::1]:11434"},
            {"provider": "hybrid", "ollama_model": "local-model"},
        )
        for builder in (micro, unknown):
            for config in configs:
                with self.subTest(builder=builder, config=config):
                    with self.assertRaisesRegex(ValueError, "resource profile"):
                        create_provider(
                            config, environ={}, resource_profile_builder=builder
                        )

    def test_llama_cpp_is_loopback_only_and_requires_model(self):
        with self.assertRaisesRegex(ValueError, "model"):
            create_provider({"provider": "llama_cpp"}, environ={})
        provider = create_provider({"provider": "llama_cpp", "llama_cpp_model": "local-test"}, environ={},
            resource_profile_builder=lambda: build_resource_profile(8 * 1024 ** 3))
        self.assertIsInstance(provider, LlamaCppProvider)
        with self.assertRaisesRegex(ValueError, "loopback"):
            create_provider({"provider": "llama_cpp", "llama_cpp_model": "local-test",
                "llama_cpp_base_url": "http://example.com:8080/v1"}, environ={},
                resource_profile_builder=lambda: build_resource_profile(8 * 1024 ** 3))

    def test_micro_and_unknown_profiles_block_llama_cpp(self):
        for builder in (lambda: build_resource_profile(512 * 1024 ** 2),
            lambda: ResourceProfile("unknown", None, False, 0, 512, 1, False, "test fixture")):
            with self.assertRaisesRegex(ValueError, "resource profile"):
                create_provider({"provider": "llama_cpp", "llama_cpp_model": "local-test"}, environ={}, resource_profile_builder=builder)

    def test_micro_profile_does_not_block_explicit_remote_ollama(self):
        provider = create_provider(
            {"provider": "ollama", "ollama_model": "remote-model",
             "ollama_base_url": "https://inference.example.net:11434"},
            environ={},
            resource_profile_builder=lambda: build_resource_profile(512 * 1024 ** 2),
        )
        self.assertIsInstance(provider, OllamaProvider)

    def test_offline_provider_does_not_require_a_resource_profile(self):
        def unexpected_profile():
            raise AssertionError("offline mode must not inspect model resources")
        provider = create_provider(
            {"provider": "offline"}, environ={},
            resource_profile_builder=unexpected_profile,
        )
        self.assertIsInstance(provider, OfflineProvider)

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

    def test_hybrid_cloud_allowlist_does_not_enable_cloud_dispatch(self):
        provider = create_provider(
            {"provider": "hybrid", "ollama_model": "local-model"},
            environ={
                "YUKI_CLOUD_MODEL": "cloud-model",
                "YUKI_CLOUD_TASKS": "summarize_public_page",
                "OPENAI_API_KEY": "test-key",
            },
        )
        self.assertIsInstance(provider, HybridProvider)
        self.assertEqual(provider.cloud_tasks, frozenset({"summarize_public_page"}))
        self.assertFalse(provider.cloud_routing_enabled)
        # This unit test exercises routing, not whether an Ollama daemon is running.
        with patch.object(provider.local_provider, "is_available", return_value=True), patch.object(
            provider.local_provider, "generate", return_value="local result"
        ) as local_generate:
            self.assertEqual(provider.generate_for("summarize_public_page", "public text"), "local result")
        local_generate.assert_called_once_with("public text")

    def test_hybrid_cloud_authority_requires_a_trusted_principal(self):
        config = {"provider": "hybrid", "ollama_model": "local-model"}
        with self.assertRaisesRegex(TypeError, "gateway, principal and policy revision"):
            create_provider(
                config, environ={},
                cloud_authorization_gateway=object(),
                cloud_policy_revision="policy-v1",
            )
        with self.assertRaisesRegex(TypeError, "cloud_principal must be an authenticated Principal"):
            create_provider(
                config, environ={},
                cloud_authorization_gateway=object(),
                cloud_principal=object(),
                cloud_policy_revision="policy-v1",
            )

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

    def test_unknown_provider_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "provider must be one of"):
            create_provider({"provider": "automatic-cloud-fallback"})

    def test_unknown_provider_is_rejected_before_local_adapter_construction(self):
        with patch("providers.factory.OllamaProvider") as ollama:
            with self.assertRaisesRegex(ValueError, "provider must be one of"):
                create_provider({"provider": "automatic-cloud-fallback"}, environ={})
        ollama.assert_not_called()


if __name__ == "__main__":
    unittest.main()
