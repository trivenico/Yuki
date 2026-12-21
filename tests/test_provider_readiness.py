import unittest

from core.provider_readiness import build_provider_readiness


class ProviderReadinessTests(unittest.TestCase):
    def test_openai_reports_setup_without_exposing_key(self):
        result = build_provider_readiness(
            {"provider": "openai", "openai_model": "model-x"},
            environ={"OPENAI_API_KEY": "never-print-this"},
        )
        self.assertEqual(result["status"], "configured")
        self.assertFalse(result["verified"])
        self.assertNotIn("never-print-this", str(result))

    def test_openai_requires_key_and_model(self):
        result = build_provider_readiness(
            {"provider": "openai", "openai_model": "model-x"},
            environ={"OPENAI_API_KEY": ""},
        )
        self.assertEqual(result["status"], "needs_setup")
        self.assertFalse(result["verified"])

    def test_ollama_requires_executable_and_model(self):
        result = build_provider_readiness(
            {"provider": "ollama", "ollama_model": "local-model"},
            environ={},
            executable_finder=lambda name: "/usr/bin/ollama" if name == "ollama" else None,
        )
        self.assertEqual(result["status"], "configured")
        self.assertIn("not verified", result["detail"])

    def test_gemini_cli_does_not_claim_authentication(self):
        result = build_provider_readiness(
            {"provider": "gemini"},
            environ={},
            executable_finder=lambda name: "/usr/bin/gemini" if name == "gemini" else None,
        )
        self.assertEqual(result["status"], "authentication_unverified")
        self.assertIn("authentication", result["detail"])

    def test_unsupported_provider_fails_closed(self):
        result = build_provider_readiness({"provider": "hybrid"}, environ={})
        self.assertEqual(result["status"], "invalid_configuration")
        self.assertFalse(result["verified"])

    def test_invalid_provider_type_fails_closed(self):
        result = build_provider_readiness({"provider": ["openai"]}, environ={})
        self.assertEqual(result["status"], "invalid_configuration")


if __name__ == "__main__":
    unittest.main()
