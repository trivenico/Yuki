import unittest

from core.readiness import build_readiness_report


class RuntimeReadinessTests(unittest.TestCase):
    def test_report_contains_platform_and_capability_states(self):
        report = build_readiness_report(
            environ={"YUKI_OLLAMA_MODEL": "example-model"},
            executable_finder=lambda name: None,
            module_finder=lambda name: None,
        )
        data = report.to_dict()
        self.assertTrue(data["python"])
        self.assertTrue(data["operating_system"])
        self.assertTrue(data["architecture"])
        self.assertEqual(data["capabilities"]["ollama_cli"]["status"], "unavailable")
        self.assertEqual(data["capabilities"]["ollama_model_config"]["status"], "configured")
        self.assertEqual(data["capabilities"]["pytorch"]["status"], "unavailable")
        self.assertEqual(data["capabilities"]["onnxruntime"]["status"], "unavailable")

    def test_report_never_claims_model_or_accelerator_is_verified(self):
        report = build_readiness_report(
            environ={"YUKI_OLLAMA_MODEL": "example-model"},
            executable_finder=lambda name: "/usr/bin/ollama",
            module_finder=lambda name: object(),
        ).to_dict()
        self.assertIn("not verified", report["capabilities"]["ollama_cli"]["detail"])
        self.assertIn("not verified", report["capabilities"]["ollama_model_config"]["detail"])
        self.assertIn("not verified", report["capabilities"]["pytorch"]["detail"])
        self.assertIn("not verified", report["capabilities"]["onnxruntime"]["detail"])

    def test_empty_environment_reports_model_unconfigured(self):
        report = build_readiness_report(
            environ={},
            executable_finder=lambda name: None,
            module_finder=lambda name: None,
        )
        self.assertEqual(report.capabilities["ollama_model_config"].status, "unconfigured")

    def test_report_includes_workspace_knowledge_health_when_supplied(self):
        report = build_readiness_report(
            environ={},
            executable_finder=lambda name: None,
            module_finder=lambda name: None,
            knowledge_status={
                "status": "degraded",
                "sources": {"active": 2, "stale": 1, "removed": 0, "recovery_review": 1},
                "orphaned_records": 3,
                "backup": "invalid",
            },
        ).to_dict()
        capability = report["capabilities"]["knowledge_registry"]
        self.assertEqual(capability["status"], "degraded")
        self.assertIn("orphaned_records=3", capability["detail"])
        self.assertIn("backup=invalid", capability["detail"])

    def test_report_marks_knowledge_not_checked_without_workspace_context(self):
        report = build_readiness_report(
            environ={}, executable_finder=lambda name: None, module_finder=lambda name: None,
        )
        self.assertEqual(report.capabilities["knowledge_registry"].status, "not_checked")


if __name__ == "__main__":
    unittest.main()
