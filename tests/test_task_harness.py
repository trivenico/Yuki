import unittest

from core.task_harness import (
    HarnessComponentRef,
    TaskBudget,
    TaskHarness,
    TaskScopedToolPolicy,
)


_DIGEST_A = "a" * 64
_DIGEST_B = "b" * 64


class TrustedPolicy:
    def __init__(self, allowed):
        self.allowed = set(allowed)
        self.requests = []

    def authorize_tool(self, name):
        self.requests.append(name)
        return name in self.allowed


class TaskHarnessTests(unittest.TestCase):
    def harness(self, **overrides):
        values = {
            "task_id": "task-123",
            "goal": "Research and summarize the requested topic.",
            "domain": "research",
            "base_harness_id": "baseline-v1",
            "component_refs": (
                HarnessComponentRef("system_prompt", "v1", _DIGEST_A),
                HarnessComponentRef("tool_guidance", "v1", _DIGEST_A),
            ),
            "tool_scope": ("search", "read_file"),
            "verifier_ids": ("source_quality",),
            "budget": TaskBudget(max_model_turns=4, max_tool_calls=8),
        }
        values.update(overrides)
        return TaskHarness(**values)

    def test_harness_is_immutable_and_versioned(self):
        harness = self.harness()
        with self.assertRaises((AttributeError, TypeError)):
            harness.task_id = "other"
        self.assertEqual(harness.schema_version, 1)

    def test_adaptation_changes_only_allowlisted_component_refs(self):
        harness = self.harness()
        adapted = harness.adapted({
            "system_prompt": HarnessComponentRef("system_prompt", "v2", _DIGEST_B)
        })
        self.assertNotEqual(adapted.component_refs, harness.component_refs)
        self.assertEqual(adapted.task_id, harness.task_id)
        self.assertEqual(adapted.tool_scope, harness.tool_scope)
        self.assertEqual(adapted.budget, harness.budget)
        self.assertEqual(
            {item.name: item.version for item in adapted.component_refs}["system_prompt"],
            "v2",
        )

    def test_adaptation_cannot_change_security_or_unknown_components(self):
        harness = self.harness()
        for protected in ("permissions", "sandbox", "tenant_policy", "secrets", "approval_policy"):
            with self.subTest(component=protected), self.assertRaises(PermissionError):
                harness.adapted({
                    protected: HarnessComponentRef(protected, "v2", _DIGEST_B)
                })
        with self.assertRaises(PermissionError):
            harness.adapted({
                "new_component": HarnessComponentRef("new_component", "v1", _DIGEST_B)
            })

    def test_adaptation_requires_matching_component_reference(self):
        harness = self.harness()
        with self.assertRaises(ValueError):
            harness.adapted({"system_prompt": HarnessComponentRef(
                "tool_guidance", "v2", _DIGEST_B
            )})
        with self.assertRaises(ValueError):
            harness.adapted({})

    def test_tool_schemas_are_filtered_to_task_scope(self):
        harness = self.harness()
        definitions = [
            {"type": "function", "function": {"name": "search", "parameters": {}}},
            {"type": "function", "function": {"name": "delete_everything", "parameters": {}}},
        ]
        filtered = harness.filter_tool_definitions(definitions)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["function"]["name"], "search")

    def test_task_scope_alone_never_grants_tool_permission(self):
        harness = self.harness(tool_scope=("search", "delete_everything"))
        trusted = TrustedPolicy({"search"})
        policy = TaskScopedToolPolicy(harness, trusted)
        self.assertTrue(policy.authorize_tool("search"))
        self.assertFalse(policy.authorize_tool("delete_everything"))
        self.assertFalse(policy.authorize_tool("not_in_harness"))
        self.assertEqual(trusted.requests, ["search", "delete_everything"])

    def test_trusted_policy_errors_fail_closed(self):
        class BrokenPolicy:
            def authorize_tool(self, name):
                raise RuntimeError("policy unavailable")
        policy = TaskScopedToolPolicy(self.harness(), BrokenPolicy())
        self.assertFalse(policy.authorize_tool("search"))

    def test_invalid_harness_budgets_and_scopes_are_rejected(self):
        with self.assertRaises(ValueError):
            TaskBudget(max_tool_calls=True)
        with self.assertRaises(ValueError):
            self.harness(tool_scope=("search", "search"))
        with self.assertRaises(ValueError):
            self.harness(verifier_ids=("verify", "verify"))
        with self.assertRaises(ValueError):
            self.harness(adaptable_components=frozenset({"permissions"}))
        with self.assertRaises(ValueError):
            HarnessComponentRef("system_prompt", "v1", "not-a-sha256-digest")


if __name__ == "__main__":
    unittest.main()
