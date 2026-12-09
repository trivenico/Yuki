import unittest

from core.context_budget import allocate_context_budget


class TaskResultContextBudgetTests(unittest.TestCase):
    def test_explicit_task_result_has_its_own_bounded_allocation(self):
        budget = allocate_context_budget(
            system_text="trusted guidance",
            user_text="Use task result task-123",
            total_chars=30_000,
            history_chars=4_000,
            continuity_chars=2_000,
            owner_memory_chars=2_000,
            working_memory_chars=1_000,
            task_result_chars=5_000,
            reserve_chars=1_000,
            max_system_chars=10_000,
        )
        self.assertEqual(budget.task_result_chars, 5_000)
        self.assertLessEqual(
            budget.mandatory_chars + budget.optional_context_chars + budget.reserved_chars,
            budget.total_chars,
        )

    def test_task_result_budget_shrinks_when_capacity_is_tight(self):
        budget = allocate_context_budget(
            system_text="guidance",
            user_text="question",
            total_chars=2_000,
            history_chars=500,
            continuity_chars=500,
            owner_memory_chars=500,
            working_memory_chars=500,
            task_result_chars=1_000,
            reserve_chars=500,
            max_system_chars=1_000,
        )
        self.assertEqual(budget.history_chars, 500)
        self.assertEqual(budget.owner_memory_chars, 500)
        self.assertEqual(budget.working_memory_chars, 492)
        self.assertEqual(budget.task_result_chars, 0)
        self.assertEqual(budget.continuity_chars, 0)

    def test_task_result_budget_rejects_invalid_limits(self):
        with self.assertRaises(ValueError):
            allocate_context_budget(
                system_text="guidance",
                user_text="question",
                task_result_chars=16_385,
            )


if __name__ == "__main__":
    unittest.main()
