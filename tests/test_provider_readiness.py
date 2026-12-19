import unittest

from core.provider_readiness import build_provider_readiness


class ProviderReadinessTests(unittest.TestCase):
    def test_openai_reports_missing_key_without_disclosing_secret(self):
        result = build_provider_readiness(
            {"provider": "openai", "openai_model": "gpt-4.1-mini"},
            environ={"OPENAI_API_KEY": ""},
            executable_finder=lambda _name: None,
        )
        self.assertEqual(result["status"], "needs_setup")
        self.assertFalse(result["verified"])
        self.assertNotIn("OPENAI_API_KEY=", str(result))
        self.assertNotIn("secret-value", str(result))

    def test_openai_reports_configured_without_live_request(self):
        result = build_provider_readiness(
            {"provider": "openai", "openai_model": "gpt-4.1-mini"},
            environ={"OPENAI_API_KEY": "secret-value"},
        )
        self.assertEqual(result["status"], "configured")
        self.assertFalse(result["verified"])
        self.assertNotIn("secret-value", str(result))

    def test_ollama_requires_executable_and_model_name(self):
        result = build_provider_readiness(
            {"provider": "ollama", "ollama_model": "qwen-local"},
            executable_finder=lambda name: "/usr/bin/ollama" if name == "ollama" else None,
        )
        self.assertEqual(result["status"], "configured")
        self.assertIn("not verified", result["detail"])

    def test_gemini_requires_cli_but_does_not_claim_authentication(self):
        result = build_provider_readiness(
            {"provider": "gemini"},
            executable_finder=lambda name: "/usr/bin/gemini" if name == "gemini" else None,
        )
        self.assertEqual(result["status"], "configured")
        self.assertIn("authentication", result["detail"])

    def test_provider_selection_comes_from_validated_config(self):
        result = build_provider_readiness(
            {"provider": "openai", "openai_model": "gpt-4.1-mini"},
            environ={"YUKI_PROVIDER": "ollama", "OPENAI_API_KEY": "present"},
            executable_finder=lambda _name: None,
        )
        self.assertEqual(result["provider"], "openai")
        self.assertEqual(result["status"], "configured")

    def test_hybrid_requires_local_route_and_reports_cloud_route_separately(self):
        result = build_provider_readiness(
            {"provider": "hybrid", "ollama_model": "qwen-local"},
            environ={"YUKI_CLOUD_TASKS": "research", "YUKI_CLOUD_MODEL": "gpt-4.1-mini"},
            executable_finder=lambda name: "/usr/bin/ollama" if name == "ollama" else None,
        )
        self.assertEqual(result["status"], "configured")
        self.assertIn("cloud tasks are not fully configured", result["detail"])
        self.assertFalse(result["verified"])

    def test_unsloth_requires_model_and_secret_without_live_probe(self):
        result = build_provider_readiness(
            {"provider": "unsloth", "unsloth_model": "served-model",
             "unsloth_base_url": "http://127.0.0.1:30000/v1"},
            environ={"YUKI_LOCAL_OPENAI_API_KEY": "local-secret"},
        )
        self.assertEqual(result["status"], "configured")
        self.assertFalse(result["verified"])
        self.assertNotIn("local-secret", str(result))

    def test_unsloth_rejects_untrusted_endpoint_in_readiness(self):
        for endpoint in (
            "http://localhost:30000/v1",
            "http://192.168.1.20:30000/v1",
            "https://example.com/v1",
            "http://127.0.0.1:30000/v1?token=secret",
        ):
            with self.subTest(endpoint=endpoint):
                result = build_provider_readiness(
                    {"provider": "unsloth", "unsloth_model": "served-model",
                     "unsloth_base_url": endpoint},
                    environ={"YUKI_LOCAL_OPENAI_API_KEY": "local-secret"},
                )
                self.assertEqual(result["status"], "needs_setup")
                self.assertFalse(result["verified"])

    def test_offline_provider_is_ready_without_credentials(self):
        result = build_provider_readiness({"provider": "offline"}, environ={})
        self.assertEqual(result["status"], "configured")
        self.assertFalse(result["verified"])
        self.assertIn("deterministic", result["detail"].lower())

    def test_unsloth_reports_missing_local_secret(self):
        result = build_provider_readiness(
            {"provider": "unsloth", "unsloth_model": "served-model"},
            environ={},
        )
        self.assertEqual(result["status"], "needs_setup")
        self.assertIn("YUKI_LOCAL_OPENAI_API_KEY", result["detail"])

    def test_unknown_provider_fails_closed(self):
        result = build_provider_readiness(
            {"provider": "unknown"},
            executable_finder=lambda _name: None,
        )
        self.assertEqual(result["status"], "invalid_configuration")
        self.assertFalse(result["verified"])


if __name__ == "__main__":
    unittest.main()
