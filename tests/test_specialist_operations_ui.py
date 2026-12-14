import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class SpecialistOperationsUITests(unittest.TestCase):
    def test_operations_panels_are_present_in_web_shell(self):
        html = (ROOT / "ui" / "web" / "index.html").read_text(encoding="utf-8")
        for element_id in (
            "specialist-audit-status", "specialist-audit-results",
            "agent-catalog-pending-list", "agent-catalog-history-list",
            "agent-activation-list", "worker-fleet-summary",
            "worker-fleet-list", "worker-fleet-audit",
            "worker-fleet-integrity", "stop-worker-fleet",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', html)

    def test_console_uses_only_authenticated_governance_and_read_mostly_fleet_routes(self):
        script = (ROOT / "ui" / "web" / "chat.js").read_text(encoding="utf-8")
        for route in (
            "/v1/specialist-tool-audit/status",
            "/v1/specialist-tool-audit/integrity",
            "/v1/specialist-tool-audit/metrics",
            "/v1/specialist-tool-audit/trends",
            "/v1/agent-manifests/pending",
            "/v1/agent-manifests/governance",
            "/v1/agent-activations/",
            "/v1/worker-fleet",
            "/v1/worker-fleet/audit/verify",
            "/v1/worker-fleet/stop",
        ):
            with self.subTest(route=route):
                self.assertIn(route, script)
        self.assertNotIn("/v1/worker-fleet/start", script)
        self.assertNotIn("/v1/worker-fleet/restart", script)


if __name__ == "__main__":
    unittest.main()
