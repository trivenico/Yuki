import unittest

from intelligence.status import build_intelligence_status


class IntelligenceStatusTests(unittest.TestCase):
    def test_status_is_read_only_and_does_not_claim_agi_or_asi(self):
        calls = []
        def catalog(*, config, environ):
            calls.append((config, environ))
            return [{
                "name": "ollama", "label": "Ollama", "implemented": True,
                "ready": True, "selected": True, "privacy": "local_runtime",
                "capabilities": ["text", "local_inference"],
                "status": "model_configured_runtime_not_probed",
                "credential": "never-copy-this",
            }]
        report = build_intelligence_status(
            {"provider": "ollama"}, environ={"TOKEN": "never-copy-this"},
            provider_catalog_builder=catalog,
        )
        self.assertEqual(len(calls), 1)
        self.assertTrue(report["read_only"])
        self.assertFalse(report["network_requests_performed"])
        self.assertFalse(report["provider_initialized"])
        self.assertFalse(report["tool_execution_enabled"])
        self.assertFalse(report["agi_claim"])
        self.assertFalse(report["asi_claim"])
        self.assertEqual(report["agi_assessment"]["status"], "not_assessed")
        self.assertEqual(report["selected_provider"]["name"], "ollama")
        self.assertNotIn("never-copy-this", str(report))
        self.assertNotIn("credential", str(report))

    def test_provider_metadata_is_projected_onto_bounded_schema(self):
        report = build_intelligence_status(
            {"provider": "ollama"},
            provider_catalog_builder=lambda **kwargs: [{
                "name": "ollama", "label": "L" * 500, "privacy": "P" * 500,
                "capabilities": ["text", object(), "bad capability"],
                "status": "token=secret", "credential": "secret",
                "ready": True, "implemented": True,
            }],
        )
        provider = report["providers"][0]
        self.assertEqual(provider["label"], "unknown")
        self.assertEqual(provider["privacy"], "unknown")
        self.assertEqual(provider["capabilities"], ["text"])
        self.assertEqual(provider["status"], "unknown")
        self.assertNotIn("secret", str(report))

    def test_malformed_selected_provider_is_not_echoed(self):
        report = build_intelligence_status(
            {"provider": "OPENAI_API_KEY=secret"},
            provider_catalog_builder=lambda **kwargs: [],
        )
        self.assertEqual(report["selected_provider"]["name"], "unconfigured")
        self.assertNotIn("secret", str(report))

    def test_component_presence_is_not_claimed_as_production_acceptance(self):
        report = build_intelligence_status(
            {"provider": "offline"},
            provider_catalog_builder=lambda **kwargs: [],
        )
        self.assertIn("not evidence of end-to-end production acceptance", report["foundations_note"])
        self.assertTrue(all(
            item["status"] == "component_present_not_end_to_end_verified"
            for item in report["model_independent_foundations"]
        ))


    def test_cli_exposes_status_without_initializing_a_provider(self):
        import json
        from unittest.mock import patch
        from yuki_cli import build_parser, run_cli

        parser = build_parser()
        choices = parser._subparsers._group_actions[0].choices
        intelligence_choices = choices["intelligence"]._subparsers._group_actions[0].choices
        self.assertIn("status", intelligence_choices)
        output = []
        with patch("yuki_cli.create_provider", side_effect=AssertionError("provider must not initialize")):
            code = run_cli(
                ["intelligence", "status"],
                config_loader=lambda: {"provider": "offline"},
                output_fn=output.append,
            )
        self.assertEqual(code, 0)
        self.assertEqual(len(output), 1)
        report = json.loads(output[0])
        self.assertTrue(report["read_only"])
        self.assertFalse(report["agi_claim"])
        self.assertFalse(report["asi_claim"])

    def test_rejects_invalid_config_and_unbounded_catalog(self):
        with self.assertRaisesRegex(TypeError, "config must be a dictionary"):
            build_intelligence_status(None)
        with self.assertRaisesRegex(TypeError, "bounded list"):
            build_intelligence_status(
                {}, provider_catalog_builder=lambda **kwargs: [{}] * 65,
            )


if __name__ == "__main__":
    unittest.main()
