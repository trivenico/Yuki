import unittest
from dataclasses import dataclass
from unittest.mock import patch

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
            "secret": "must never be copied",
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
        self.assertNotIn("secret", str(result))
        self.assertEqual(result["resource_profile"]["name"], "lite")

    def test_provider_catalog_fields_are_typed_and_bounded(self):
        def catalog(*, config, environ):
            return [{
                "name": "ollama",
                "label": "Ollama" * 100,
                "implemented": True,
                "ready": True,
                "selected": True,
                "privacy": "x" * 1000,
                "capabilities": ["text", object(), "bad capability", "safe:capability"],
                "status": "credential=secret",
                "credential": "secret-value",
            }]

        result = build_intelligence_status(
            {"provider": "ollama"},
            resource_profile_builder=FakeProfile,
            provider_catalog_builder=catalog,
        )
        provider = result["providers"][0]
        self.assertEqual(provider["label"], "unknown")
        self.assertEqual(provider["privacy"], "unknown")
        self.assertEqual(provider["capabilities"], ["text", "safe:capability"])
        self.assertEqual(provider["status"], "unknown")
        self.assertNotIn("secret-value", str(result))

    def test_malformed_provider_identifier_is_not_echoed(self):
        result = build_intelligence_status(
            {"provider": "OPENAI_API_KEY=secret"},
            resource_profile_builder=FakeProfile,
            provider_catalog_builder=lambda **kwargs: [],
        )
        self.assertEqual(result["selected_provider"]["name"], "unconfigured")
        self.assertNotIn("secret", str(result))

    def test_default_resource_profile_uses_host_resource_detection(self):
        with patch(
            "intelligence.status.build_resource_profile",
            return_value=FakeProfile(),
        ) as profile_builder:
            result = build_intelligence_status(
                {"provider": "ollama"},
                environ={},
                provider_catalog_builder=lambda **kwargs: [],
            )
        profile_builder.assert_called_once_with()
        self.assertEqual(result["resource_profile"]["name"], "lite")
        self.assertEqual(
            result["resource_profile"]["total_memory_bytes"],
            2 * 1024**3,
        )

    def test_malformed_resource_profile_name_falls_back_to_unknown(self):
        result = build_intelligence_status(
            {"provider": "ollama"},
            resource_profile_builder=lambda: {
                "name": ["unexpected", "unhashable"],
                "detection": "test fixture",
            },
            provider_catalog_builder=lambda **kwargs: [],
        )
        self.assertEqual(result["resource_profile"]["name"], "unknown")

    def test_resource_profile_failure_degrades_to_unknown_without_leaking_error(self):
        def broken_profile():
            raise OSError("private host path /srv/yuki/secrets")

        result = build_intelligence_status(
            {"provider": "ollama"},
            resource_profile_builder=broken_profile,
            provider_catalog_builder=lambda **kwargs: [],
        )

        self.assertEqual(result["resource_profile"]["name"], "unknown")
        self.assertIsNone(result["resource_profile"]["total_memory_bytes"])
        self.assertEqual(result["resource_profile"]["detection"], "unavailable")
        self.assertNotIn("/srv/yuki/secrets", str(result))

    def test_falsey_injected_resource_profile_builder_is_honored(self):
        class FalseyBuilder:
            def __bool__(self):
                return False

            def __call__(self):
                return FakeProfile()

        result = build_intelligence_status(
            {"provider": "ollama"},
            resource_profile_builder=FalseyBuilder(),
            provider_catalog_builder=lambda **kwargs: [],
        )

        self.assertEqual(result["resource_profile"]["name"], "lite")
        self.assertEqual(
            result["resource_profile"]["total_memory_bytes"],
            2 * 1024**3,
        )

    def test_invalid_config_is_rejected(self):
        with self.assertRaisesRegex(TypeError, "config must be a dictionary"):
            build_intelligence_status(None)


if __name__ == "__main__":
    unittest.main()
