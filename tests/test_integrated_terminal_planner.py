import unittest

from integrated_terminal import build_planner


class IntegratedTerminalPlannerWiringTests(unittest.TestCase):
    def test_planner_uses_configured_step_limit(self):
        planner = build_planner({"max_agent_steps": 3})
        self.assertEqual(planner.max_steps, 3)

    def test_planner_rejects_invalid_step_limit(self):
        with self.assertRaises(ValueError):
            build_planner({"max_agent_steps": 0})


if __name__ == "__main__":
    unittest.main()
