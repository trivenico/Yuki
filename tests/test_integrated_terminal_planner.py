import unittest

from core.planner import Planner
from integrated_terminal import Planner as TerminalPlanner


class IntegratedTerminalPlannerWiringTests(unittest.TestCase):
    def test_interactive_terminal_uses_shared_bounded_planner(self):
        planner = TerminalPlanner(max_steps=3)
        self.assertIsInstance(planner, Planner)
        self.assertEqual(planner.max_steps, 3)

    def test_planner_rejects_invalid_step_limit(self):
        with self.assertRaises(ValueError):
            TerminalPlanner(max_steps=0)


if __name__ == "__main__":
    unittest.main()
