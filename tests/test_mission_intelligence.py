import unittest

from automation.agent_coordinator import AgentPlanError
from automation.mission_intelligence import parse_untrusted_mission_draft


class MissionIntelligenceTests(unittest.TestCase):
    def _payload(self):
        return {
            "objective": "Prepare a sourced market report",
            "summary": "Research public sources, then write a report",
            "subtasks": [
                {
                    "subtask_id": "research",
                    "description": "Collect approved public sources",
                    "required_capabilities": ["research"],
                    "required_permissions": ["web:read"],
                    "depends_on": [],
                    "requires_approval": False,
                },
                {
                    "subtask_id": "write",
                    "description": "Prepare the report",
                    "required_capabilities": ["write"],
                    "required_permissions": [],
                    "depends_on": ["research"],
                    "requires_approval": False,
                },
            ],
        }

    def test_untrusted_draft_is_normalized_and_cannot_disable_approval(self):
        draft = parse_untrusted_mission_draft(self._payload())
        self.assertEqual(draft.objective, "Prepare a sourced market report")
        self.assertEqual(len(draft.subtasks), 2)
        self.assertTrue(all(task.requires_approval for task in draft.subtasks))
        self.assertEqual(draft.subtasks[1].depends_on, ("research",))

    def test_rejects_extra_top_level_or_subtask_fields(self):
        payload = self._payload()
        payload["owner_id"] = "attacker"
        with self.assertRaises(ValueError):
            parse_untrusted_mission_draft(payload)
        payload = self._payload()
        payload["subtasks"][0]["task_id"] = "forged"
        with self.assertRaises(ValueError):
            parse_untrusted_mission_draft(payload)

    def test_rejects_invalid_dependency_graph(self):
        payload = self._payload()
        payload["subtasks"][0]["depends_on"] = ["write"]
        with self.assertRaises((ValueError, AgentPlanError)):
            parse_untrusted_mission_draft(payload)

    def test_rejects_unbounded_and_malformed_values(self):
        payload = self._payload()
        payload["objective"] = " "
        with self.assertRaises(ValueError):
            parse_untrusted_mission_draft(payload)
        payload = self._payload()
        payload["subtasks"][0]["requires_approval"] = "false"
        with self.assertRaises(ValueError):
            parse_untrusted_mission_draft(payload)
        payload = self._payload()
        payload["subtasks"] = payload["subtasks"] * 11
        with self.assertRaises(ValueError):
            parse_untrusted_mission_draft(payload)


if __name__ == "__main__":
    unittest.main()
