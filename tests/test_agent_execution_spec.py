import unittest

from automation.agent_execution_spec import (
    AgentExecutionSpec,
    ExecutionBudget,
    validate_execution_graph,
)


class ExecutionBudgetTests(unittest.TestCase):
    def test_defaults_are_bounded(self):
        budget = ExecutionBudget()
        self.assertEqual(budget.max_runtime_seconds, 300)
        self.assertEqual(budget.max_memory_mb, 512)
        self.assertEqual(budget.max_steps, 20)

    def test_rejects_boolean_and_out_of_range_values(self):
        for kwargs in (
            {"max_runtime_seconds": True},
            {"max_runtime_seconds": 0},
            {"max_memory_mb": 15},
            {"max_tokens": 1_000_001},
            {"max_steps": 21},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                ExecutionBudget(**kwargs)


class AgentExecutionSpecTests(unittest.TestCase):
    def make_spec(self, **overrides):
        values = {
            "spec_id": "research.summary",
            "role": "researcher",
            "instructions": "Summarize supplied material and cite evidence.",
            "capabilities": ("knowledge.read",),
            "dependencies": (),
            "input_contract": {"type": "object", "required": ["query"]},
            "output_types": ("text", "markdown"),
        }
        values.update(overrides)
        return AgentExecutionSpec(**values)

    def test_round_trip_is_canonical_and_immutable(self):
        spec = self.make_spec()
        restored = AgentExecutionSpec.from_dict(spec.to_dict())
        self.assertEqual(restored.to_dict(), spec.to_dict())
        with self.assertRaises(TypeError):
            spec.input_contract["new"] = "value"
        self.assertEqual(spec.input_contract["required"], ("query",))

    def test_rejects_unknown_fields_and_malformed_contracts(self):
        raw = self.make_spec().to_dict()
        raw["shell"] = True
        with self.assertRaisesRegex(ValueError, "unknown_fields"):
            AgentExecutionSpec.from_dict(raw)
        with self.assertRaises(ValueError):
            self.make_spec(input_contract={"bad": float("nan")})
        with self.assertRaises(ValueError):
            self.make_spec(input_contract={"nested": [[[[[[[[[[[[[[[[[[0]]]]]]]]]]]]]]]]]]})

    def test_rejects_invalid_ids_capabilities_and_self_dependency(self):
        for kwargs in (
            {"spec_id": "../escape"},
            {"role": " "},
            {"capabilities": ("Workspace.Read",)},
            {"dependencies": ("research.summary",)},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.make_spec(**kwargs)

    def test_rejects_duplicate_and_unbounded_sequences(self):
        with self.assertRaisesRegex(ValueError, "duplicates"):
            self.make_spec(capabilities=("memory.read", "memory.read"))
        with self.assertRaises(ValueError):
            self.make_spec(capabilities=tuple(f"capability.{i}" for i in range(33)))

    def test_rejects_unsupported_policies_and_outputs(self):
        for kwargs in (
            {"approval_policy": "auto_approve"},
            {"retry_policy": "always"},
            {"output_types": ("binary",)},
            {"output_types": ()},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.make_spec(**kwargs)

    def test_spec_serialization_has_a_hard_size_limit(self):
        spec = self.make_spec(instructions="x" * 4000)
        with self.assertRaisesRegex(ValueError, "byte_limit"):
            spec.to_dict()

    def test_spec_never_encodes_execution_authority(self):
        spec = self.make_spec()
        encoded = spec.to_dict()
        self.assertNotIn("authorization", encoded)
        self.assertNotIn("credential", encoded)
        self.assertNotIn("provider", encoded)
        self.assertEqual(encoded["approval_policy"], "required")


class ExecutionGraphTests(unittest.TestCase):
    def test_returns_deterministic_topological_order(self):
        first = AgentExecutionSpec("first", "researcher", "Gather evidence.")
        second = AgentExecutionSpec("second", "analyst", "Analyze evidence.", dependencies=("first",))
        third = AgentExecutionSpec("third", "writer", "Write report.", dependencies=("second",))
        self.assertEqual(validate_execution_graph((third, first, second)), ("first", "second", "third"))

    def test_rejects_missing_dependencies_duplicate_ids_and_cycles(self):
        first = AgentExecutionSpec("first", "researcher", "Gather evidence.", dependencies=("missing",))
        with self.assertRaisesRegex(ValueError, "dependency_missing"):
            validate_execution_graph((first,))
        duplicate = AgentExecutionSpec("same", "researcher", "One.")
        duplicate_two = AgentExecutionSpec("same", "writer", "Two.")
        with self.assertRaisesRegex(ValueError, "unique"):
            validate_execution_graph((duplicate, duplicate_two))
        a = AgentExecutionSpec("a", "researcher", "A.", dependencies=("b",))
        b = AgentExecutionSpec("b", "writer", "B.", dependencies=("a",))
        with self.assertRaisesRegex(ValueError, "cycle"):
            validate_execution_graph((a, b))

    def test_graph_size_and_type_are_bounded(self):
        with self.assertRaises(ValueError):
            validate_execution_graph(())
        with self.assertRaises(ValueError):
            validate_execution_graph(tuple(
                AgentExecutionSpec(f"agent{i}", "worker", "Bounded task.")
                for i in range(65)
            ))
        with self.assertRaises(TypeError):
            validate_execution_graph(("not-a-spec",))


if __name__ == "__main__":
    unittest.main()
