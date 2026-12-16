import unittest
from dataclasses import dataclass

from intelligence.status import build_intelligence_status


@dataclass(frozen=True)
class FakeProfile:
    def to_dict(self):
        return {
            "name": "lite",
            "total_memory_bytes": 2 * 1024**3,
            "model_loading_allowed": True,
            "recommended_model_memory_bytes": 768 * 1024**2,
            "max_context_tokens": 1024,
            "max_concurrent_tasks": 1,
            "voice_recommended": False,
            "detection": "test fixture",
        }


class IntelligenceStatusTests(unittest.TestCase):
    def test_status_is_read_only_and_does_not_claim_agi_or_asi(self):
        calls = {"profile": 0, "catalog": 0}

        def profile():
            calls["profile"] += 1
            return FakeProfile()

        def catalog(*, config, environ):
            calls["catalog"] += 1
            return [{
                "name": "ollama",
                "label": "Ollama",
                "implemented": True,
                "ready": True,
                "selected": True,
                "privacy": "local_runtime",
                "capabilities": ["text", "local_inference"],
                "status": "model_configured_runtime_not_probed",
                "credential": "must never be copied",
            }]

        result = build_intelligence_status(
            {"provider": "ollama"},
            environ={"YUKI_OLLAMA_MODEL": "small-model"},
            resource_profile_builder=profile,
            provider_catalog_builder=catalog,
        )
        self.assertEqual(calls, {"profile": 1, "catalog": 1})
        self.assertTrue(result["read_only"])
        self.assertFalse(result["network_requests_performed"])
        self.assertFalse(result["tool_execution_enabled"])
        self.assertFalse(result["agi_claim"])
        self.assertFalse(result["asi_claim"])
        self.assertEqual(result["agi_assessment"]["status"], "not_assessed")
        self.assertEqual(result["selected_provider"]["name"], "ollama")
        self.assertNotIn("credential", str(result))
        self.assertEqual(result["resource_profile"]["name"], "lite")

    def test_invalid_config_is_rejected(self):
        with self.assertRaisesRegex(TypeError, "config must be a dictionary"):
            build_intelligence_status(None)


if __name__ == "__main__":
    unittest.main()
