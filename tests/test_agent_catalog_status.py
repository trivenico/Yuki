import unittest

from automation.agent_catalog_status import build_agent_catalog_status


class AgentCatalogStatusTests(unittest.TestCase):
    def test_catalog_roles_are_joined_to_registered_enabled_handlers(self):
        report = build_agent_catalog_status(
            [{
                "agent_id": "research",
                "capabilities": ("research", "research-analyst"),
                "enabled": True,
            }],
            ("research",),
        )
        entry = next(item for item in report["entries"]
                     if item["capability_id"] == "research-analyst")
        self.assertEqual(entry["status"], "handler_registered")
        self.assertEqual(entry["registrations"][0]["agent_id"], "research")
        self.assertFalse(report["execution_enabled"])

    def test_enabled_registration_without_handler_is_not_reported_ready(self):
        report = build_agent_catalog_status(
            [{
                "agent_id": "writer",
                "capabilities": ("writing-editor",),
                "enabled": True,
            }],
            (),
        )
        entry = next(item for item in report["entries"]
                     if item["capability_id"] == "writing-editor")
        self.assertEqual(entry["status"], "registered_without_handler")

    def test_disabled_registration_is_distinct_from_planned(self):
        report = build_agent_catalog_status(
            [{
                "agent_id": "research",
                "capabilities": ("research-analyst",),
                "enabled": False,
            }],
            ("research",),
        )
        entry = next(item for item in report["entries"]
                     if item["capability_id"] == "research-analyst")
        self.assertEqual(entry["status"], "registered_disabled")
        planned = next(item for item in report["entries"]
                       if item["capability_id"] == "writing-editor")
        self.assertEqual(planned["status"], "planned")

    def test_rejects_malformed_registry_projection(self):
        with self.assertRaises(ValueError):
            build_agent_catalog_status([{
                "agent_id": "",
                "capabilities": (),
                "enabled": True,
            }])


if __name__ == "__main__":
    unittest.main()
