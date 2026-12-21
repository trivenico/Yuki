import unittest

from providers.factory import create_provider
from providers.gemini_cli import GeminiCLIProvider
from providers.hybrid import HybridProvider
from providers.mock import MockProvider
from providers.openai_compatible import OpenAICompatibleProvider
from providers.ollama import OllamaProvider
from providers.offline import OfflineProvider
from core.resource_profile import ResourceProfile, build_resource_profile


class ProviderFactoryTests(unittest.TestCase):
    def test_offline_provider_is_model_free_and_never_proposes_tools(self):
        provider = create_provider({"provider": "offline"}, environ={})
        self.assertIsInstance(provider, OfflineProvider)
        self.assertTrue(provider.is_available())
        self.assertIn("deterministic offline mode", provider.generate("hello").lower())
        response = provider.generate_chat(
            messages=[{"role": "user", "content": "hello"}], tools=[], tool_choice="none"
        )
        self.assertEqual(response["tool_calls"], {"tool_calls": []})
        with self.assertRaisesRegex(ValueError, "does not execute"):
            provider.generate_chat(
                messages=[{"role": "user", "content": "run"}],
                tools=[{"type": "function", "function": {"name": "shell"}}],
            )

    def test_offline_provider_bounds_prompts_and_validates_transcripts(self):
        provider = create_provider({"provider": "offline"}, environ={})
        with self.assertRaisesRegex(ValueError, "offline limit"):
            provider.generate("x" * 20_001)
        with self.assertRaisesRegex(ValueError, "role or content"):
            provider.generate_chat(
                messages=[{"role": [], "content": "hello"}], tools=[],
            )

    def test_low_resource_profile_blocks_local_model_providers(self):
        micro = lambda: build_resource_profile(512 * 1024 ** 2)
        unknown = lambda: ResourceProfile("unknown", None, False, 0, 512, 1, False, "test")
        for profile_builder in (micro, unknown):
            for config in (
                {"provider": "ollama", "ollama_model": "local-model"},
                {"provider": "hybrid", "ollama_model": "local-model"},
                {"provider": "unsloth", "unsloth_model": "local-model"},
            ):
                with self.subTest(profile=profile_builder().name, config=config):
                    with self.assertRaisesRegex(ValueError, "resource profile"):
                        create_provider(
                            config, environ={"YUKI_LOCAL_OPENAI_API_KEY": "test-key"},
                            resource_profile_builder=profile_builder,
                        )

    def test_remote_ollama_is_not_blocked_by_host_resource_profile(self):
        provider = create_provider(
            {"provider": "ollama", "ollama_model": "remote-model",
             "ollama_base_url": "https://inference.example.net:11434"},
            environ={}, resource_profile_builder=lambda: build_resource_profile(512 * 1024 ** 2),
        )
        self.assertIsInstance(provider, OllamaProvider)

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

    def test_unknown_provider_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "provider must be one of"):
            create_provider({"provider": "automatic-cloud-fallback"})

    def test_unsloth_provider_uses_loopback_only_openai_compatible_adapter(self):
        from providers.local_openai_compatible import LocalOpenAICompatibleProvider
        provider = create_provider(
            {"provider": "unsloth", "unsloth_model": "local-model"},
            environ={"YUKI_LOCAL_OPENAI_API_KEY": "local-secret"},
        )
        self.assertIsInstance(provider, LocalOpenAICompatibleProvider)
        self.assertEqual(provider.model, "local-model")
        self.assertEqual(provider.base_url, "http://127.0.0.1:30000/v1")
        self.assertTrue(provider.is_available())

    def test_unsloth_provider_rejects_non_loopback_endpoints(self):
        from providers.local_openai_compatible import LocalOpenAICompatibleProvider
        for endpoint in (
            "http://192.168.1.10:30000/v1",
            "http://localhost:30000/v1",
            "https://example.com/v1",
            "http://127.0.0.1:30000/v1?token=secret",
            "http://user:pass@127.0.0.1:30000/v1",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(ValueError):
                    LocalOpenAICompatibleProvider("local-model", base_url=endpoint, environ={})

    def test_allowlist_and_boolean_consent_do_not_replace_trusted_cloud_authorization(self):
        class Provider:
            def __init__(self):
                self.calls = []

            def is_available(self):
                return True

            def generate(self, prompt):
                self.calls.append(prompt)
                return "generated"

        local, cloud = Provider(), Provider()
        provider = HybridProvider(
            local, cloud, cloud_tasks={"research"},
        )
        with self.assertRaisesRegex(
            PermissionError, "trusted_cloud_authorization_unavailable"
        ):
            provider.generate_classified(
                "research", "public research prompt",
                data_classification="public",
                cloud_consent=True,
                cloud_consent_id="consent-123",
            )
        self.assertEqual(local.calls, [])
        self.assertEqual(cloud.calls, [])

    def test_cloud_authorization_dependencies_must_be_complete_and_hybrid_only(self):
        with self.assertRaisesRegex(TypeError, "gateway, principal and policy revision"):
            create_provider(
                {"provider": "hybrid", "ollama_model": "local-model"},
                environ={}, cloud_authorization_gateway=object(),
            )
        with self.assertRaisesRegex(ValueError, "only valid for the hybrid"):
            create_provider(
                {"provider": "offline"}, environ={},
                cloud_authorization_gateway=object(),
                cloud_principal=object(), cloud_policy_revision="policy-v1",
            )

    def test_unsloth_provider_requires_explicit_model_and_optional_auth_is_not_assumed(self):
        from providers.local_openai_compatible import LocalOpenAICompatibleProvider
        with self.assertRaises(ValueError):
            create_provider({"provider": "unsloth"}, environ={})
        provider = create_provider(
            {"provider": "unsloth", "unsloth_model": "local-model"},
            environ={},
        )
        self.assertFalse(provider.is_available())
        with self.assertRaisesRegex(RuntimeError, "YUKI_LOCAL_OPENAI_API_KEY"):
            provider.generate("health check")


if __name__ == "__main__":
    unittest.main()
