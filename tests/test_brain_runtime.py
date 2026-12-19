import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core.brain_runtime import BrainRuntime


class BrainRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tasks = (
            SimpleNamespace(
                task_id="research",
                description="Gather evidence",
                required_capabilities=("research",),
                depends_on=(),
                requires_approval=True,
            ),
            SimpleNamespace(
                task_id="summary",
                description="Summarize verified findings",
                required_capabilities=("reporting",),
                depends_on=("research",),
                requires_approval=False,
            ),
        )
        self.planner = Mock()
        self.planner.decompose.return_value = self.tasks
        self.coordinator = Mock()
        self.coordinator.submit.return_value = SimpleNamespace(plan_id="plan-123")
        self.coordinator.advance.return_value = SimpleNamespace(plan_id="plan-123", subtasks=())
        self.coordinator.get_plan.return_value = SimpleNamespace(plan_id="plan-123")
        self.worker_runtime = SimpleNamespace(
            coordinator=self.coordinator,
            operator_actor_id="local-operator",
        )
        self.brain = BrainRuntime(self.planner, self.worker_runtime)

    def test_create_plan_persists_planner_dag_then_advances(self):
        result = self.brain.create_plan("Research and summarize the topic")

        self.planner.decompose.assert_called_once_with("Research and summarize the topic")
        submit_args = self.coordinator.submit.call_args.kwargs
        self.assertEqual(submit_args["actor_id"], "local-operator")
        self.assertTrue(submit_args["idempotency_key"].startswith("brain:"))
        submitted = submit_args["subtasks"]
        self.assertEqual([item.subtask_id for item in submitted], ["research", "summary"])
        self.assertEqual(submitted[1].depends_on, ("research",))
        self.assertFalse(submitted[1].requires_approval)
        self.coordinator.advance.assert_called_once_with(
            actor_id="local-operator", plan_id="plan-123"
        )
        self.assertIs(result, self.coordinator.advance.return_value)

    def test_create_plan_reuses_caller_idempotency_key_for_retries(self):
        self.brain.create_plan(
            "Research and summarize the topic",
            idempotency_key="request-42",
        )
        self.assertEqual(
            self.coordinator.submit.call_args.kwargs["idempotency_key"],
            "brain:request-42",
        )

    def test_create_plan_rejects_invalid_idempotency_key_before_planning(self):
        for key in ("", "  ", "x" * 181, chr(0)):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.brain.create_plan("Research topic", idempotency_key=key)
        self.planner.decompose.assert_not_called()
        self.coordinator.submit.assert_not_called()

    def test_get_plan_uses_operator_identity_and_normalizes_id(self):
        result = self.brain.get_plan("  plan-123  ")
        self.coordinator.get_plan.assert_called_once_with(
            actor_id="local-operator", plan_id="plan-123"
        )
        self.assertIs(result, self.coordinator.get_plan.return_value)

    def test_get_plan_rejects_empty_or_oversized_id(self):
        for plan_id in ("", "  ", "x" * 201, None):
            with self.subTest(plan_id=plan_id):
                with self.assertRaises(ValueError):
                    self.brain.get_plan(plan_id)
        self.coordinator.get_plan.assert_not_called()

    def test_constructor_requires_planner_and_authorized_worker_runtime(self):
        with self.assertRaises(TypeError):
            BrainRuntime(object(), self.worker_runtime)
        with self.assertRaises(TypeError):
            BrainRuntime(self.planner, SimpleNamespace(
                coordinator=self.coordinator, operator_actor_id=""
            ))
        with self.assertRaises(TypeError):
            BrainRuntime(self.planner, SimpleNamespace(
                coordinator=SimpleNamespace(submit=Mock()),
                operator_actor_id="local-operator",
            ))


if __name__ == "__main__":
    unittest.main()
