"""Contract tests for Yuki's initial executable specialist cohort."""
from __future__ import annotations

import unittest

from automation.initial_specialists import build_initial_specialist_cohort
from automation.capability_catalog import get_capability


class InitialSpecialistCohortTests(unittest.TestCase):
    def test_initial_cohort_is_small_explicit_and_read_only(self):
        agents, roles = build_initial_specialist_cohort()
        self.assertEqual(
            tuple(agent.agent_id for agent in agents),
            ("research-analyst", "code-reviewer", "test-engineer", "security-architect"),
        )
        self.assertEqual(
            roles,
            {
                "research-analyst": "research",
                "code-reviewer": "coding",
                "test-engineer": "testing",
                "security-architect": "security",
            },
        )
        for agent in agents:
            self.assertTrue(agent.enabled)
            self.assertEqual(agent.action, "emit")
            self.assertEqual(agent.permissions, frozenset())
            self.assertEqual(len(agent.capabilities), 1)
            capability_id = next(iter(agent.capabilities))
            self.assertIsNotNone(get_capability(capability_id))

    def test_cohort_factory_returns_independent_role_mapping(self):
        _agents, first_roles = build_initial_specialist_cohort()
        _agents, second_roles = build_initial_specialist_cohort()
        first_roles.clear()
        self.assertEqual(len(second_roles), 4)


if __name__ == "__main__":
    unittest.main()
