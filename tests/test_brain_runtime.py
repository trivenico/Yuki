import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core.brain_runtime import BrainRuntime


class BrainRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tasks = (
            SimpleNamespace(task_id="research", description="Gather evidence",
                            required_capabilities=("research",), depends_on=(),
                            requires_approval=True),
            SimpleNamespace(task_id="summary", description="Summarize verified findings",
                            required_capabilities=("reporting",), depends_on=("research",),
                            requires_approval=False),
        )
        self.planner = Mock()
        self.planner.decompose.return_value = self.tasks
        self.coordinator = Mock()
        self.coordinator.submit.return_value = SimpleNamespace(plan_id="plan-123")
        self.coordinator.advance.return_value = SimpleNamespace(plan_id="plan-123", subtasks=())
        self.coordinator.get_plan.return_value = SimpleNamespace(plan_id="plan-123")
        self.worker_runtime = SimpleNamespace(
            coordinator=self.coordinator, operator_actor_id="local-operator",
        )
        self.brain = BrainRuntime(self.planner, self.worker_runtime)

    def test_create_plan_persists_planner_dag_then_advances(self):
        result = self.brain.create_plan("Research and summarize the topic")
        self.planner.decompose.assert_called_once_with("Research and summarize the topic")
        args = self.coordinator.submit.call_args.kwargs
        self.assertEqual(args["actor_id"], "local-operator")
        self.assertTrue(args["idempotency_key"].startswith("brain:"))
        self.assertEqual([item.subtask_id for item in args["subtasks"]],
                         ["research", "summary"])
        self.assertEqual(args["subtasks"][1].depends_on, ("research",))
        self.assertFalse(args["subtasks"][1].requires_approval)
        self.coordinator.advance.assert_called_once_with(
            actor_id="local-operator", plan_id="plan-123")
        self.assertIs(result, self.coordinator.advance.return_value)

    def test_create_plan_validates_goal_and_idempotency_key(self):
        for goal in ("", " ", None, "x" * 4001):
            with self.subTest(goal=goal):
                with self.assertRaises(ValueError):
                    self.brain.create_plan(goal)
        for key in ("", " ", "x" * 181, "bad\x00key"):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.brain.create_plan("valid goal", idempotency_key=key)
        self.coordinator.submit.assert_not_called()

    def test_create_plan_rejects_unencodable_and_oversized_utf8_idempotency_keys(self):
        for key in ("bad-" + chr(0xD800), "é" * 91):
            with self.subTest(key=repr(key)):
                with self.assertRaisesRegex(ValueError, "bounded UTF-8"):
                    self.brain.create_plan("valid goal", idempotency_key=key)
        self.planner.decompose.assert_not_called()
        self.coordinator.submit.assert_not_called()

    def test_retries_can_reuse_idempotency_key(self):
        self.brain.create_plan("goal", idempotency_key="request-1")
        self.assertEqual(self.coordinator.submit.call_args.kwargs["idempotency_key"],
                         "brain:request-1")

    def test_get_plan_is_operator_scoped_and_validated(self):
        self.brain.get_plan(" plan-123 ")
        self.coordinator.get_plan.assert_called_once_with(
            actor_id="local-operator", plan_id="plan-123")
        for value in ("", " ", None, "x" * 201):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.brain.get_plan(value)

    def test_constructor_rejects_incomplete_dependencies(self):
        with self.assertRaises(TypeError):
            BrainRuntime(object(), self.worker_runtime)
        with self.assertRaises(TypeError):
            BrainRuntime(self.planner, SimpleNamespace(
                coordinator=self.coordinator, operator_actor_id=""))
        with self.assertRaises(TypeError):
            BrainRuntime(self.planner, SimpleNamespace(
                coordinator=SimpleNamespace(submit=Mock()),
                operator_actor_id="local-operator"))


    def test_create_plan_rejects_unbounded_planner_output_before_dispatch(self):
        def endless_tasks():
            index = 0
            while True:
                yield SimpleNamespace(
                    task_id=f"task-{index}",
                    description="bounded task",
                    required_capabilities=("research",),
                    depends_on=(),
                    requires_approval=True,
                )
                index += 1

        self.planner.decompose.return_value = endless_tasks()
        with self.assertRaisesRegex(ValueError, "between 1 and 10 tasks"):
            self.brain.create_plan("valid goal")
        self.coordinator.submit.assert_not_called()

    def test_create_plan_rejects_malformed_planner_graph_before_dispatch(self):
        invalid_graphs = (
            (
                SimpleNamespace(task_id="duplicate", description="A", required_capabilities=("research",), depends_on=(), requires_approval=True),
                SimpleNamespace(task_id="duplicate", description="B", required_capabilities=("research",), depends_on=(), requires_approval=True),
            ),
            (
                SimpleNamespace(task_id="first", description="A", required_capabilities=("research",), depends_on=("second",), requires_approval=True),
                SimpleNamespace(task_id="second", description="B", required_capabilities=("research",), depends_on=("first",), requires_approval=True),
            ),
            (
                SimpleNamespace(task_id="first", description="A", required_capabilities=("Research",), depends_on=(), requires_approval=True),
            ),
            (
                SimpleNamespace(task_id="first", description="A", required_capabilities=("research",), depends_on=("missing",), requires_approval=True),
            ),
            (
                SimpleNamespace(task_id="first", description="A", required_capabilities=("research",), depends_on=(), requires_approval=1),
            ),
        )
        for graph in invalid_graphs:
            with self.subTest(graph=graph):
                self.planner.decompose.return_value = graph
                with self.assertRaises(ValueError):
                    self.brain.create_plan("valid goal")
                self.coordinator.submit.assert_not_called()

    def test_create_plan_rejects_incomplete_task_contract_before_dispatch(self):
        self.planner.decompose.return_value = (SimpleNamespace(task_id="missing-fields"),)
        with self.assertRaisesRegex(ValueError, "complete PlanTask contract"):
            self.brain.create_plan("valid goal")
        self.coordinator.submit.assert_not_called()

    def test_create_plan_rejects_empty_planner_output_before_dispatch(self):
        self.planner.decompose.return_value = ()
        with self.assertRaisesRegex(ValueError, "between 1 and 10 tasks"):
            self.brain.create_plan("valid goal")
        self.coordinator.submit.assert_not_called()

    def test_create_plan_rejects_non_iterable_planner_output_before_dispatch(self):
        self.planner.decompose.return_value = None
        with self.assertRaisesRegex(ValueError, "planner must return an iterable"):
            self.brain.create_plan("valid goal")
        self.coordinator.submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
