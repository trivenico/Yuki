"""Read-only main-runtime integration inventory coverage."""
import unittest

from core.integration_status import build_integration_report


class IntegrationStatusTests(unittest.TestCase):
    def test_reports_composed_disabled_and_missing_integrations(self):
        report = build_integration_report(
            {"provider": object(), "conversation_runtime": object(), "stt": object()},
            {"voice_enabled": False, "sandbox_enabled": True},
            registered_skill_count=7,
        )
        rows = {row["key"]: row for row in report["integrations"]}
        self.assertEqual(rows["provider"]["status"], "composed")
        self.assertEqual(rows["stt"]["status"], "disabled")
        self.assertEqual(rows["sandbox"]["status"], "unavailable")
        self.assertEqual(rows["specialist_runtime"]["status"], "not_configured")
        self.assertEqual(rows["registered_skills"]["status"], "inventory_only")
        self.assertEqual(report["status"], "degraded")

    def test_report_is_explicitly_non_executing_and_optional_absence_is_not_failure(self):
        report = build_integration_report(
            {"provider": object(), "conversation_runtime": object()},
            {"voice_enabled": False, "security_lab_enabled": False},
        )
        self.assertEqual(report["status"], "composed")
        self.assertIn("no network", report["semantics"].lower())
        self.assertEqual(report["agent_catalog"]["total"], 100)
        self.assertFalse(report["agent_catalog"]["execution_enabled"])

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(TypeError):
            build_integration_report([], {})


if __name__ == "__main__":
    unittest.main()
