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
        self.assertEqual(approvals, ["agent:researcher", "agent:reporter"])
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

    def test_unapproved_summary_task_does_not_request_approval(self):
        approvals = []
        registry = AgentRegistry((
            Agent("reporter", ("reporting",), lambda task, deps: "done"),
        ))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: approvals.append(request.action) or True)
        ).execute((
            PlanTask("summary", "Summarize", ("reporting",), requires_approval=False),
        ))
        self.assertTrue(result.completed)
        self.assertEqual(approvals, [])

    def test_registry_enforces_explicit_config_allowlist(self):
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
        with self.assertRaises(ValueError):
            AgentRegistry.from_config(
                (Agent("researcher", ("research",), handler),),
                {"agent_allowlist": "researcher"},
            )

    def test_approval_is_bound_to_task_agent_and_action_and_audited(self):
        requests = []
        events = []
        registry = AgentRegistry((
            Agent("researcher", ("research",), lambda task, deps: {"ok": True}),
        ))
        gate = PermissionGate(
            lambda request: requests.append(request) or True,
            audit_sink=events.append,
        )
        result = AgentOrchestrator(registry, gate).execute((
            PlanTask("research-42", "Collect evidence", ("research",)),
        ))
        self.assertTrue(result.completed)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].task_id, "research-42")
        self.assertEqual(requests[0].agent, "researcher")
        self.assertEqual(requests[0].action, "agent:researcher")
        self.assertEqual(events, [{
            "event": "approval_decided",
            "action": "agent:researcher",
            "risk": "medium",
            "task_id": "research-42",
            "agent": "researcher",
            "approved": True,
        }])

    def test_audit_failure_fails_closed_before_handler(self):
        calls = []
        registry = AgentRegistry((
            Agent("researcher", ("research",), lambda task, deps: calls.append("ran")),
        ))
        gate = PermissionGate(
            lambda request: True,
            audit_sink=lambda event: (_ for _ in ()).throw(OSError("audit unavailable")),
        )
        result = AgentOrchestrator(registry, gate).execute((
            PlanTask("research", "Collect evidence", ("research",)),
        ))
        self.assertEqual(result.executions[0].status, "denied")
        self.assertEqual(calls, [])

    def test_denied_approval_is_audited_without_sensitive_reason(self):
        events = []
        gate = PermissionGate(lambda request: False, audit_sink=events.append)
        self.assertFalse(gate.request(
            "agent:researcher", "private task details", "high",
            task_id="task-9", agent="researcher",
        ))
        self.assertEqual(events[0]["approved"], False)
        self.assertEqual(events[0]["task_id"], "task-9")
        self.assertNotIn("private task details", repr(events))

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

    def test_rejects_excessive_depth_and_node_count(self):
        too_deep = {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": 1}}}}}}}}}
        too_many = list(range(1001))
        for invalid in (too_deep, too_many):
            registry = AgentRegistry((Agent("worker", ("research",), lambda task, deps: invalid),))
            result = AgentOrchestrator(registry, PermissionGate(lambda request: True)).execute((
                PlanTask("work", "Work", ("research",)),
            ))
            self.assertEqual(result.executions[0].status, "failed")

    def test_runtime_per_agent_quota_stops_excess_tasks(self):
        calls = []
        registry = AgentRegistry((Agent(
            "researcher", ("research",), lambda task, deps: calls.append(task.task_id) or {"ok": True}
        ),))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: True), max_tasks_per_agent=1
        ).execute((
            PlanTask("first", "First", ("research",), requires_approval=False),
            PlanTask("second", "Second", ("research",), requires_approval=False),
        ))
        self.assertEqual([item.status for item in result.executions], ["completed", "blocked"])
        self.assertEqual(calls, ["first"])
        self.assertIn("quota", result.executions[1].reason)

    def test_security_audit_failure_prevents_handler_invocation(self):
        calls = []
        registry = AgentRegistry((Agent(
            "researcher", ("research",), lambda task, deps: calls.append("invoked")
        ),))
        result = AgentOrchestrator(
            registry,
            PermissionGate(lambda request: True),
            security_audit_sink=lambda event: (_ for _ in ()).throw(OSError("audit down")),
        ).execute((PlanTask("sensitive", "Sensitive operation", ("research",)),))
        self.assertEqual(result.executions[0].status, "denied")
        self.assertEqual(calls, [])

    def test_security_audit_events_are_structured_and_omit_task_description(self):
        events = []
        registry = AgentRegistry((Agent(
            "researcher", ("research",), lambda task, deps: {"ok": True}
        ),))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: True),
            security_audit_sink=events.append,
        ).execute((PlanTask("audit-task", "private customer data", ("research",)),),
                  execution_id=None)
        self.assertTrue(result.completed)
        self.assertEqual([event["event"] for event in events],
                         ["handler_authorized", "handler_finished"])
        self.assertEqual(events[0]["outcome"], "allowed")
        self.assertNotIn("private customer data", repr(events))

    def test_agent_quota_configuration_is_validated(self):
        registry = AgentRegistry((Agent("worker", ("research",), lambda task, deps: None),))
        with self.assertRaises(ValueError):
            AgentOrchestrator(registry, PermissionGate(lambda request: True),
                              max_tasks=2, max_tasks_per_agent=3)


if __name__ == "__main__":
    unittest.main()
