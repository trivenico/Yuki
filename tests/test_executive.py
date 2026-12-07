import hashlib
import unittest

from core.executive import ExecutivePlanner
from core.planner import Planner


class ExecutivePlannerTests(unittest.TestCase):
    def test_proposal_combines_bounded_dag_with_catalog_discovery(self):
        result = ExecutivePlanner().propose(
            "Research and build a secure app, then test and report results"
        )
        self.assertEqual(result.activation_state, "proposal_only")
        self.assertFalse(result.dispatchable)
        self.assertEqual(
            result.request_digest,
            hashlib.sha256(result.goal.encode("utf-8")).hexdigest(),
        )
        by_id = {item.task.task_id: item for item in result.tasks}
        self.assertEqual(
            by_id["implementation"].task.depends_on,
            ("research",),
        )
        self.assertTrue(by_id["research"].candidate_capabilities)
        self.assertTrue(all(
            candidate["dispatchable"] is False
            for item in result.tasks
            for candidate in item.candidate_capabilities
        ))

    def test_catalog_candidates_are_not_promoted_to_runtime_agents(self):
        result = ExecutivePlanner().propose("Research the best local-first AI memory systems")
        candidates = [
            candidate
            for item in result.tasks
            for candidate in item.candidate_capabilities
        ]
        self.assertTrue(all(candidate["execution_mode"] == "not_implemented" for candidate in candidates))
        self.assertTrue(all(candidate["dispatchable"] is False for candidate in candidates))

    def test_planner_is_injected_and_limits_proposals(self):
        result = ExecutivePlanner(planner=Planner(max_steps=1)).propose("Help me reason about a design")
        self.assertEqual(len(result.tasks), 1)

    def test_invalid_goal_and_candidate_limit_are_rejected(self):
        for value in (0, 6, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ExecutivePlanner(max_candidates=value)
        for goal in ("", "  ", "x" * 2001, None):
            with self.subTest(goal=goal), self.assertRaises(ValueError):
                ExecutivePlanner().propose(goal)


if __name__ == "__main__":
    unittest.main()
