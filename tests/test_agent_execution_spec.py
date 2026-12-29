import unittest

from automation.agent_execution_spec import (
    AgentExecutionSpec,
    ExecutionBudget,
    validate_execution_graph,
)


class AgentExecutionSpecTests(unittest.TestCase):
    def test_execution_spec_round_trips_canonical_json(self):
        spec = AgentExecutionSpec(
            spec_id="research", role="researcher",
            instructions="Collect evidence and summarize it.",
            capabilities=("web.read", "files.read"),
            input_contract={"query": "Yuki roadmap", "filters": {"recent": True}},
            output_types=("text", "json"),
        )
        restored = AgentExecutionSpec.from_dict(spec.to_dict())
        self.assertEqual(restored.to_dict(), spec.to_dict())

    def test_input_contract_is_immutable_and_detached_from_caller(self):
        source = {"nested": {"items": [1, 2]}}
        spec = AgentExecutionSpec("safe", "researcher", "Read only.", input_contract=source)
        source["nested"]["items"].append(3)
        self.assertEqual(spec.to_dict()["input_contract"]["nested"]["items"], [1, 2])
        with self.assertRaises(TypeError):
            spec.input_contract["new"] = "value"

    def test_rejects_non_json_or_unbounded_input_contracts(self):
        contracts = (
            {"x": float("nan")},
            {"x": float("inf")},
            {"x": object()},
            {"x": "a" * 4097},
            {"x": {"y": {"z": {"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}}}}},
            {"x": list(range(65))},
        )
        for contract in contracts:
            with self.subTest(contract_type=type(contract["x"]).__name__):
                with self.assertRaises(ValueError):
                    AgentExecutionSpec(
                        "safe", "researcher", "Read only.", input_contract=contract
                    )

    def test_rejects_cyclic_input_contract_without_recursion_failure(self):
        value = {}
        value["self"] = value
        with self.assertRaises(ValueError):
            AgentExecutionSpec("safe", "researcher", "Read only.", input_contract=value)

    def test_budget_rejects_boolean_and_out_of_range_values(self):
        with self.assertRaises(ValueError):
            ExecutionBudget(max_steps=True)
        with self.assertRaises(ValueError):
            ExecutionBudget(max_memory_mb=1)

    def test_rejects_unsupported_spec_fields_and_duplicate_capabilities(self):
        with self.assertRaises(ValueError):
            AgentExecutionSpec.from_dict({
                "spec_id": "safe", "role": "researcher",
                "instructions": "Read only.", "permissions": ["admin"],
            })
        with self.assertRaises(ValueError):
            AgentExecutionSpec(
                "safe", "researcher", "Read only.",
                capabilities=("files.read", "files.read"),
            )

    def test_execution_graph_is_deterministic_and_dependency_ordered(self):
        specs = (
            AgentExecutionSpec("final", "reporter", "Summarize.", dependencies=("research",)),
            AgentExecutionSpec("research", "researcher", "Collect evidence."),
        )
        self.assertEqual(validate_execution_graph(specs), ("research", "final"))

    def test_execution_graph_rejects_missing_dependencies_and_cycles(self):
        with self.assertRaisesRegex(ValueError, "unknown dependencies"):
            validate_execution_graph((
                AgentExecutionSpec("final", "reporter", "Summarize.", dependencies=("missing",)),
            ))
        with self.assertRaisesRegex(ValueError, "cycle"):
            validate_execution_graph((
                AgentExecutionSpec("a", "worker", "A.", dependencies=("b",)),
                AgentExecutionSpec("b", "worker", "B.", dependencies=("a",)),
            ))

    def test_from_dict_rejects_oversized_arrays_before_spec_construction(self):
        with self.assertRaisesRegex(ValueError, "bounded array"):
            AgentExecutionSpec.from_dict({
                "spec_id": "safe",
                "role": "researcher",
                "instructions": "Read only.",
                "capabilities": ["files.read"] * 33,
            })


if __name__ == "__main__":
    unittest.main()
