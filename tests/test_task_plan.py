import unittest

from core.task_plan import (
    advance_task_plan_checkpoint, complete_task_step, ready_task_steps, validate_task_plan,
)


class TaskPlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = {
            "schema_version": 1,
            "steps": [
                {"id": "research", "title": "Gather evidence", "depends_on": []},
                {"id": "draft", "title": "Prepare a draft", "depends_on": ["research"]},
                {"id": "review", "title": "Review the draft", "depends_on": ["draft"]},
                {"id": "notify", "title": "Notify the owner", "depends_on": ["review"]},
            ],
        }

    def test_ready_steps_follow_dependencies_and_preserve_plan_order(self):
        self.assertEqual(
            ready_task_steps(self.plan, []),
            [{"id": "research", "title": "Gather evidence", "depends_on": []}],
        )
        completed = complete_task_step(self.plan, [], "research")
        self.assertEqual(completed, ["research"])
        self.assertEqual(
            ready_task_steps(self.plan, completed),
            [{"id": "draft", "title": "Prepare a draft", "depends_on": ["research"]}],
        )

    def test_independent_steps_can_progress_without_ordering_assumptions(self):
        plan = {
            "schema_version": 1,
            "steps": [
                {"id": "a", "title": "A", "depends_on": []},
                {"id": "b", "title": "B", "depends_on": []},
                {"id": "c", "title": "C", "depends_on": ["a", "b"]},
            ],
        }
        self.assertEqual([x["id"] for x in ready_task_steps(plan, [])], ["a", "b"])
        self.assertEqual(
            [x["id"] for x in ready_task_steps(plan, ["a"])], ["b"],
        )
        self.assertEqual(
            [x["id"] for x in ready_task_steps(plan, ["a", "b"])], ["c"],
        )

    def test_rejects_cycles_unknown_dependencies_and_duplicate_ids(self):
        invalid_plans = [
            {"schema_version": 1, "steps": [
                {"id": "a", "title": "A", "depends_on": ["b"]},
                {"id": "b", "title": "B", "depends_on": ["a"]},
            ]},
            {"schema_version": 1, "steps": [
                {"id": "a", "title": "A", "depends_on": ["missing"]},
            ]},
            {"schema_version": 1, "steps": [
                {"id": "a", "title": "A", "depends_on": []},
                {"id": "a", "title": "Duplicate", "depends_on": []},
            ]},
        ]
        for plan in invalid_plans:
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                validate_task_plan(plan)

    def test_cannot_complete_a_step_before_dependencies(self):
        with self.assertRaisesRegex(ValueError, "not currently ready"):
            complete_task_step(self.plan, [], "draft")

    def test_rejects_unknown_duplicate_and_non_string_progress(self):
        for completed in (["unknown"], ["research", "research"], [["research"]]):
            with self.subTest(completed=completed), self.assertRaises(ValueError):
                ready_task_steps(self.plan, completed)

    def test_checkpoint_transition_records_only_authoritatively_confirmed_ready_step(self):
        checkpoint = {
            "schema_version": 1,
            "completed_step_ids": [],
            "pending_step_id": "research",
            "working_state": {"opaque": "preserved"},
        }
        updated = advance_task_plan_checkpoint(self.plan, checkpoint, "research")
        self.assertEqual(
            updated["working_state"]["task_plan_completed_step_ids"], ["research"],
        )
        self.assertEqual(updated["pending_step_id"], None)
        self.assertEqual(updated["working_state"]["opaque"], "preserved")
        self.assertEqual(checkpoint["working_state"], {"opaque": "preserved"})
        self.assertEqual(
            [step["id"] for step in ready_task_steps(
                self.plan, updated["working_state"]["task_plan_completed_step_ids"],
            )],
            ["draft"],
        )

    def test_checkpoint_transition_rejects_out_of_order_step_without_mutation(self):
        checkpoint = {
            "schema_version": 1,
            "completed_step_ids": [],
            "pending_step_id": "draft",
            "working_state": {"task_plan_completed_step_ids": []},
        }
        with self.assertRaisesRegex(ValueError, "not currently ready"):
            advance_task_plan_checkpoint(self.plan, checkpoint, "draft")
        self.assertEqual(checkpoint["working_state"]["task_plan_completed_step_ids"], [])

    def test_plan_is_canonicalized_and_input_is_not_mutated(self):
        original = {
            "schema_version": 1,
            "steps": [{"id": "a", "title": "  A  ", "depends_on": []}],
        }
        canonical = validate_task_plan(original)
        self.assertEqual(canonical["steps"][0]["title"], "A")
        self.assertEqual(original["steps"][0]["title"], "  A  ")


if __name__ == "__main__":
    unittest.main()
