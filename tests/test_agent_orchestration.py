import unittest
import math

from core.agent_orchestration import Agent, AgentOrchestrator, AgentRegistry
from core.permissions import PermissionGate
from core.planner import PlanTask


class AgentOrchestrationTests(unittest.TestCase):
    def test_executes_dependency_order_with_fresh_approval_per_task(self):
        approvals = []
        calls = []

        def approve(request):
            approvals.append(request.action)
            return True

        registry = AgentRegistry((
            Agent("researcher", ("research",), lambda task, deps: {"evidence": "checked"}),
            Agent("reporter", ("reporting",), lambda task, deps: {
                "based_on": deps["research"]["evidence"]
            }, risk="low"),
        ))
        tasks = (
            PlanTask("research", "Collect evidence", ("research",)),
            PlanTask("summary", "Summarize evidence", ("reporting",), ("research",)),
        )
        result = AgentOrchestrator(registry, PermissionGate(approve)).execute(tasks)
        self.assertTrue(result.completed)
        self.assertEqual([item.task_id for item in result.executions], ["research", "summary"])
        self.assertEqual(len(approvals), 2)
        self.assertIn("agent:researcher:task:research:sha256:", approvals[0])
        self.assertIn("agent:reporter:task:summary:sha256:", approvals[1])
        self.assertEqual(result.executions[1].result, {"based_on": "checked"})

    def test_denial_stops_before_handler_execution(self):
        calls = []
        registry = AgentRegistry((
            Agent("coder", ("coding",), lambda task, deps: calls.append("ran")),
        ))
        result = AgentOrchestrator(registry, PermissionGate(lambda request: False)).execute((
            PlanTask("implementation", "Write code", ("coding",)),
        ))
        self.assertEqual(result.executions[0].status, "denied")
        self.assertEqual(calls, [])

    def test_missing_agent_fails_closed(self):
        result = AgentOrchestrator(AgentRegistry(), PermissionGate(lambda request: True)).execute((
            PlanTask("research", "Research", ("research",)),
        ))
        self.assertEqual(result.executions[0].status, "unavailable")

    def test_handler_exception_is_sanitized_and_stops_plan(self):
        registry = AgentRegistry((
            Agent("researcher", ("research",), lambda task, deps: (_ for _ in ()).throw(OSError("secret path"))),
            Agent("reporter", ("reporting",), lambda task, deps: "never"),
        ))
        result = AgentOrchestrator(registry, PermissionGate(lambda request: True)).execute((
            PlanTask("research", "Research", ("research",)),
            PlanTask("summary", "Summarize", ("reporting",), ("research",)),
        ))
        self.assertEqual(result.executions[0].status, "failed")
        self.assertNotIn("secret path", result.executions[0].reason)
        self.assertEqual(len(result.executions), 1)

    def test_rejects_duplicate_agent_and_ambiguous_capability(self):
        handler = lambda task, deps: None
        registry = AgentRegistry((Agent("agent_a", ("research",), handler),))
        with self.assertRaises(ValueError):
            registry.register(Agent("agent_a", ("coding",), handler))
        registry.register(Agent("agent_b", ("research",), handler))
        with self.assertRaises(ValueError):
            registry.resolve("research")

    def test_task_requires_one_agent_to_cover_all_capabilities(self):
        registry = AgentRegistry((
            Agent("researcher", ("research",), lambda task, deps: "partial"),
            Agent("coder", ("coding",), lambda task, deps: "partial"),
        ))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: True)
        ).execute((
            PlanTask("combined", "Research and code", ("research", "coding")),
        ))
        self.assertEqual(result.executions[0].status, "unavailable")

    def test_multi_capability_routing_selects_agent_that_covers_full_set(self):
        registry = AgentRegistry((
            Agent("research_only", ("research",), lambda task, deps: "partial"),
            Agent("research_and_code", ("research", "coding"), lambda task, deps: "complete"),
        ))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: True)
        ).execute((
            PlanTask("combined", "Research and code", ("research", "coding")),
        ))
        self.assertTrue(result.completed)
        self.assertEqual(result.executions[0].agent, "research_and_code")

    def test_multi_capability_routing_rejects_multiple_full_owners(self):
        handler = lambda task, deps: None
        registry = AgentRegistry((
            Agent("specialist_a", ("research", "coding"), handler),
            Agent("specialist_b", ("research", "coding"), handler),
        ))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: True)
        ).execute((
            PlanTask("combined", "Research and code", ("research", "coding")),
        ))
        self.assertEqual(result.executions[0].status, "blocked")
        self.assertIsNone(result.executions[0].agent)

    def test_approval_is_bound_to_exact_task_without_leaking_description(self):
        approvals = []
        registry = AgentRegistry((
            Agent("researcher", ("research",), lambda task, deps: "done"),
        ))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: approvals.append(request) or True)
        ).execute((
            PlanTask("task_a", "Private customer record A", ("research",)),
            PlanTask("task_b", "Private customer record B", ("research",)),
        ))
        self.assertTrue(result.completed)
        self.assertEqual(len(approvals), 2)
        self.assertNotEqual(approvals[0].action, approvals[1].action)
        self.assertIn(":task:task_a:sha256:", approvals[0].action)
        self.assertIn(":task:task_b:sha256:", approvals[1].action)
        self.assertNotIn("Private customer record", approvals[0].reason)
        self.assertNotIn("Private customer record", approvals[1].reason)
        self.assertNotEqual(
            approvals[0].reason.rsplit(" ", 1)[-1],
            approvals[1].reason.rsplit(" ", 1)[-1],
        )

    def test_approval_callback_exception_fails_closed_before_handler(self):
        calls = []

        def broken_approver(request):
            raise RuntimeError("approval service unavailable")

        registry = AgentRegistry((
            Agent("coder", ("coding",), lambda task, deps: calls.append("ran")),
        ))
        result = AgentOrchestrator(
            registry, PermissionGate(broken_approver)
        ).execute((
            PlanTask("implementation", "Write code", ("coding",)),
        ))
        self.assertEqual(result.executions[0].status, "denied")
        self.assertEqual(calls, [])

    def test_plan_cannot_waive_fresh_execution_approval(self):
        approvals = []
        calls = []
        registry = AgentRegistry((
            Agent("reporter", ("reporting",), lambda task, deps: calls.append("ran") or {"summary": "done"}),
        ))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: approvals.append(request.action) or True)
        ).execute((
            PlanTask("summary", "Summarize", ("reporting",), requires_approval=False),
        ))
        self.assertTrue(result.completed)
        self.assertEqual(len(approvals), 1)
        self.assertIn("agent:reporter:task:summary:sha256:", approvals[0])
        self.assertEqual(calls, ["ran"])

    def test_plan_cannot_waive_approval_when_approval_is_denied(self):
        calls = []
        registry = AgentRegistry((
            Agent("reporter", ("reporting",), lambda task, deps: calls.append("ran"), risk="low"),
        ))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: False)
        ).execute((
            PlanTask("summary", "Summarize", ("reporting",), requires_approval=False),
        ))
        self.assertEqual(result.executions[0].status, "denied")
        self.assertEqual(calls, [])

    def test_rejects_non_json_agent_result_and_stops_dependencies(self):
        calls = []
        registry = AgentRegistry((
            Agent("researcher", ("research",), lambda task, deps: object()),
            Agent("reporter", ("reporting",), lambda task, deps: calls.append("ran")),
        ))
        result = AgentOrchestrator(registry, PermissionGate(lambda request: True)).execute((
            PlanTask("research", "Research", ("research",)),
            PlanTask("summary", "Summarize", ("reporting",), ("research",)),
        ))
        self.assertEqual(result.executions[0].status, "failed")
        self.assertEqual(result.executions[0].reason, "Agent handler returned an invalid or oversized result.")
        self.assertEqual(len(result.executions), 1)
        self.assertEqual(calls, [])

    def test_rejects_non_string_keys_and_non_finite_numbers(self):
        for invalid in ({1: "value"}, {"value": math.nan}, {"value": math.inf}):
            with self.subTest(invalid=invalid):
                registry = AgentRegistry((Agent("worker", ("research",), lambda task, deps: invalid),))
                result = AgentOrchestrator(registry, PermissionGate(lambda request: True)).execute((
                    PlanTask("work", "Work", ("research",)),
                ))
                self.assertEqual(result.executions[0].status, "failed")

    def test_rejects_circular_and_oversized_results(self):
        circular = []
        circular.append(circular)
        for invalid in (circular, {"payload": "x" * (64 * 1024)}):
            with self.subTest(kind=type(invalid).__name__):
                registry = AgentRegistry((Agent("worker", ("research",), lambda task, deps: invalid),))
                result = AgentOrchestrator(registry, PermissionGate(lambda request: True)).execute((
                    PlanTask("work", "Work", ("research",)),
                ))
                self.assertEqual(result.executions[0].status, "failed")

    def test_accepts_and_detaches_json_result(self):
        original = {"items": [1, True, None, 2.5], "label": "ok"}
        registry = AgentRegistry((Agent("worker", ("research",), lambda task, deps: original),))
        result = AgentOrchestrator(registry, PermissionGate(lambda request: True)).execute((
            PlanTask("work", "Work", ("research",)),
        ))
        self.assertTrue(result.completed)
        self.assertEqual(result.executions[0].result, original)
        self.assertIsNot(result.executions[0].result, original)
        self.assertIsNot(result.executions[0].result["items"], original["items"])

    def test_dependent_handler_cannot_mutate_stored_upstream_result(self):
        observed = []
        def mutate(task, deps):
            deps["research"]["items"].append("tampered")
            return {"ok": True}
        def inspect(task, deps):
            observed.append(list(deps["research"]["items"]))
            return {"items": deps["research"]["items"]}
        registry = AgentRegistry((
            Agent("researcher", ("research",), lambda task, deps: {"items": ["trusted"]}),
            Agent("mutator", ("mutate",), mutate),
            Agent("reviewer", ("review",), inspect),
        ))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: True),
        ).execute((
            PlanTask("research", "Research", ("research",)),
            PlanTask("mutate", "Mutate copy", ("mutate",), ("research",)),
            PlanTask("review", "Review original", ("review",), ("research",)),
        ))
        self.assertTrue(result.completed)
        self.assertEqual(observed, [["trusted"]])

    def test_rejects_excessive_depth_and_node_count(self):
        too_deep = {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": 1}}}}}}}}}
        too_many = list(range(1001))
        for invalid in (too_deep, too_many):
            registry = AgentRegistry((Agent("worker", ("research",), lambda task, deps: invalid),))
            result = AgentOrchestrator(registry, PermissionGate(lambda request: True)).execute((
                PlanTask("work", "Work", ("research",)),
            ))
            self.assertEqual(result.executions[0].status, "failed")


    def test_rejects_large_mapping_before_expanding_traversal_stack(self):
        from core.agent_results import validate_agent_result

        invalid = {str(index): index for index in range(100_000)}
        with self.assertRaisesRegex(ValueError, "too many values"):
            validate_agent_result(invalid)


    def test_registry_from_config_enforces_explicit_agent_allowlist(self):
        handler = lambda task, deps: {"ok": True}
        registry = AgentRegistry.from_config(
            (Agent("researcher", ("research",), handler),),
            {"agent_allowlist": ["researcher"]},
        )
        self.assertEqual(registry.resolve("research").name, "researcher")
        with self.assertRaisesRegex(ValueError, "allow-list"):
            AgentRegistry.from_config(
                (Agent("unlisted", ("research",), handler),),
                {"agent_allowlist": ["researcher"]},
            )
        with self.assertRaisesRegex(ValueError, "agent_allowlist"):
            AgentRegistry.from_config(
                (Agent("researcher", ("research",), handler),),
                {"agent_allowlist": "researcher"},
            )
        with self.assertRaises(ValueError):
            AgentRegistry(allowed_agents=["duplicate", "duplicate"])

    def test_registry_allowlist_is_enforced_for_later_registration(self):
        registry = AgentRegistry(allowed_agents=["researcher"])
        registry.register(Agent("researcher", ("research",), lambda task, deps: {"ok": True}))
        with self.assertRaisesRegex(ValueError, "allow-list"):
            registry.register(Agent("unlisted", ("coding",), lambda task, deps: {"ok": True}))


if __name__ == "__main__":
    unittest.main()
