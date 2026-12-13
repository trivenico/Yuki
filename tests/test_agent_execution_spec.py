import unittest

from automation.agent_execution_spec import (
    AgentExecutionSpec, ExecutionBudget, validate_execution_graph,
)


class AgentExecutionSpecTests(unittest.TestCase):
    def test_round_trip_is_canonical_and_nested_contract_is_immutable(self):
        spec = AgentExecutionSpec.from_dict({
            "spec_id": "research",
            "role": "researcher",
            "instructions": "Collect cited evidence.",
            "capabilities": ["research.read"],
            "input_contract": {"query": {"type": "string"}, "limit": 5},
            "budget": {"max_steps": 4},
        })
        self.assertEqual(AgentExecutionSpec.from_dict(spec.to_dict()), spec)
        with self.assertRaises(TypeError):
            spec.input_contract["limit"] = 10
        self.assertEqual(spec.to_dict()["input_contract"]["limit"], 5)

    def test_budget_rejects_booleans_and_out_of_range_values(self):
        for value in (True, 0, 21, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ExecutionBudget(max_steps=value)
        with self.assertRaises(ValueError):
            ExecutionBudget(max_runtime_seconds=86_401)

    def test_spec_rejects_unknown_fields_duplicate_capabilities_and_self_dependency(self):
        with self.assertRaises(ValueError):
            AgentExecutionSpec.from_dict({
                "spec_id": "research", "role": "researcher",
                "instructions": "Read.", "unexpected": True,
            })
        with self.assertRaises(ValueError):
            AgentExecutionSpec(
                "research", "researcher", "Read.",
                capabilities=("research.read", "research.read"),
            )
        with self.assertRaises(ValueError):
            AgentExecutionSpec(
                "research", "researcher", "Read.", dependencies=("research",),
            )

    def test_input_contract_rejects_non_finite_and_oversized_values(self):
        with self.assertRaises(ValueError):
            AgentExecutionSpec(
                "research", "researcher", "Read.", input_contract={"score": float("nan")},
            )
        with self.assertRaises(ValueError):
            AgentExecutionSpec(
                "research", "researcher", "Read.",
                input_contract={"schema": "x" * 5000},
            )

    def test_dependency_graph_is_deterministic_and_topological(self):
        specs = (
            AgentExecutionSpec("report", "reporter", "Write report.", dependencies=("research",)),
            AgentExecutionSpec("research", "researcher", "Collect evidence."),
            AgentExecutionSpec("test", "tester", "Verify report.", dependencies=("report",)),
        )
        order = validate_execution_graph(specs)
        self.assertLess(order.index("research"), order.index("report"))
        self.assertLess(order.index("report"), order.index("test"))
        self.assertEqual(order, validate_execution_graph(specs))

    def test_dependency_graph_rejects_missing_nodes_and_cycles(self):
        with self.assertRaisesRegex(ValueError, "unknown dependencies"):
            validate_execution_graph((
                AgentExecutionSpec("report", "reporter", "Write.", dependencies=("missing",)),
            ))
        with self.assertRaisesRegex(ValueError, "cycle"):
            validate_execution_graph((
                AgentExecutionSpec("alpha", "worker", "A.", dependencies=("beta",)),
                AgentExecutionSpec("beta", "worker", "B.", dependencies=("alpha",)),
            ))

    def test_graph_requires_bounded_tuple(self):
        with self.assertRaises(ValueError):
            validate_execution_graph([])
        with self.assertRaises(ValueError):
            validate_execution_graph(tuple(
                AgentExecutionSpec(f"agent-{index}", "worker", "Work.")
                for index in range(65)
            ))


if __name__ == "__main__":
    unittest.main()
