import json
import unittest

from core.task_harness import HarnessComponentRef, TaskBudget, TaskHarness
from core.task_toolbox import TaskToolboxSession, ToolboxEntry, ToolboxRegistry
from core.task_invocation_guard import TaskInvocationGuard, TaskInvocationPolicy
from automation.task_runtime import TaskRuntime
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace


class Policy:
    def __init__(self, allowed):
        self.allowed = set(allowed)
        self.seen = []

    def authorize_tool(self, name):
        self.seen.append(name)
        return name in self.allowed


def make_harness(scope=("echo", "danger"), budget=None):
    return TaskHarness(
        task_id="task-toolbox",
        goal="Run a scoped tool task.",
        domain="engineering",
        base_harness_id="baseline-v1",
        component_refs=(
            HarnessComponentRef("system_prompt", "v1", "a" * 64),
        ),
        tool_scope=scope,
        verifier_ids=("result_check",),
        budget=budget or TaskBudget(),
    )


class TaskToolboxSessionTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.registry = ToolboxRegistry([
            ToolboxEntry("echo", lambda raw: self.calls.append(("echo", raw)) or raw),
            ToolboxEntry("danger", lambda raw: self.calls.append(("danger", raw)) or "danger"),
            ToolboxEntry("outside", lambda raw: self.calls.append(("outside", raw)) or "outside"),
        ])

    def test_session_exposes_only_registered_tools_in_task_scope(self):
        policy = Policy({"echo", "danger", "outside"})
        session = TaskToolboxSession(make_harness(), self.registry, trusted_policy=policy)
        self.assertEqual(session.available_tool_names, ("danger", "echo"))
        schemas = [
            {"type": "function", "function": {"name": name, "parameters": {}}}
            for name in ("echo", "danger", "outside")
        ]
        self.assertEqual(
            [item["function"]["name"] for item in session.filter_tool_definitions(schemas)],
            ["echo", "danger"],
        )

    def test_task_scope_does_not_override_trusted_policy(self):
        policy = Policy({"echo"})
        session = TaskToolboxSession(make_harness(), self.registry, trusted_policy=policy)
        envelope = json.dumps({"tool_calls": [
            {"id": "call_echo", "name": "echo", "arguments": {"value": "ok"}},
            {"id": "call_danger", "name": "danger", "arguments": {}},
        ]})
        results = session.protocol.dispatch(envelope)
        self.assertEqual(len(results), 2)
        self.assertEqual(self.calls, [("echo", '{"value":"ok"}')])
        self.assertIn("blocked", results[1].output)
        self.assertEqual(policy.seen, ["echo", "danger"])

    def test_tool_outside_task_scope_is_not_registered_for_dispatch(self):
        policy = Policy({"outside"})
        session = TaskToolboxSession(
            make_harness(scope=("echo",)), self.registry, trusted_policy=policy
        )
        result = session.protocol.dispatch(json.dumps({"tool_calls": [
            {"id": "outside", "name": "outside", "arguments": {}}
        ]}))
        self.assertIn("Unknown tool", result[0].output)
        self.assertEqual(policy.seen, [])
        self.assertEqual(self.calls, [])

    def test_live_lease_loss_between_local_calls_blocks_second_side_effect(self):
        runtime = object.__new__(TaskRuntime)
        record = SimpleNamespace(
            task_id="task-toolbox",
            state="running",
            lease_owner="worker-1",
            attempts=1,
            lease_expires_at=(datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(),
        )
        runtime.get = lambda **_kwargs: record
        guard = TaskInvocationGuard(
            runtime,
            service_actor_id="yuki-service",
            task_id="task-toolbox",
            worker_id="worker-1",
            expected_attempts=1,
        )
        policy = TaskInvocationPolicy(guard, Policy({"echo", "danger"}))
        calls = []

        def first_tool(raw):
            calls.append("first")
            record.lease_owner = "replacement-worker"
            return "first completed"

        def second_tool(raw):
            calls.append("second")
            return "second completed"

        registry = ToolboxRegistry([
            ToolboxEntry("echo", first_tool),
            ToolboxEntry("danger", second_tool),
        ])
        session = TaskToolboxSession(
            make_harness(), registry, trusted_policy=policy
        )
        envelope = json.dumps({"tool_calls": [
            {"id": "call_first", "name": "echo", "arguments": {}},
            {"id": "call_second", "name": "danger", "arguments": {}},
        ]})
        results = session.protocol.dispatch(envelope)
        self.assertEqual(calls, ["first"])
        self.assertEqual(len(results), 2)
        self.assertIn("blocked", results[1].output)

    def test_session_checks_live_invocation_guard_before_each_local_side_effect(self):
        lease = {"valid": True}
        checks = []

        def invocation_guard():
            checks.append(lease["valid"])
            return lease["valid"]

        def first_tool(raw):
            lease["valid"] = False
            return "first completed"

        calls = []
        registry = ToolboxRegistry([
            ToolboxEntry("echo", first_tool),
            ToolboxEntry("danger", lambda raw: calls.append("danger") or "second"),
        ])
        session = TaskToolboxSession(
            make_harness(), registry, trusted_policy=Policy({"echo", "danger"}),
            invocation_guard=invocation_guard,
        )
        envelope = json.dumps({"tool_calls": [
            {"id": "first", "name": "echo", "arguments": {}},
            {"id": "second", "name": "danger", "arguments": {}},
        ]})
        results = session.protocol.dispatch(envelope)
        self.assertEqual(checks, [True, False])
        self.assertEqual(calls, [])
        self.assertIn("blocked", results[1].output)

    def test_session_fails_closed_when_invocation_guard_raises(self):
        calls = []
        def broken_guard():
            raise OSError("private lease storage details")

        session = TaskToolboxSession(
            make_harness(scope=("echo",)),
            ToolboxRegistry([ToolboxEntry("echo", lambda raw: calls.append(raw) or "ran")]),
            trusted_policy=Policy({"echo"}),
            invocation_guard=broken_guard,
        )
        result = session.protocol.dispatch(json.dumps({"tool_calls": [
            {"id": "guarded", "name": "echo", "arguments": {}},
        ]}))
        self.assertEqual(calls, [])
        self.assertIn("blocked", result[0].output)

    def test_invocation_guard_must_be_shared_with_remote_mcp_sessions(self):
        class Remote:
            harness = make_harness()
            available_tool_names = ("mcp.provider.read",)
            _invocation_guard = lambda self: True
            def dispatch(self, response):
                return ()
            def filter_tool_definitions(self):
                return ()

        guard = lambda: True
        with self.assertRaisesRegex(ValueError, "same task invocation guard"):
            TaskToolboxSession(
                make_harness(scope=("echo", "mcp.provider.read")),
                self.registry,
                trusted_policy=Policy({"echo"}),
                invocation_guard=guard,
                mcp_sessions=[Remote()],
            )

    def test_registry_rejects_unreviewed_or_duplicate_entries(self):
        with self.assertRaises(ValueError):
            ToolboxRegistry([ToolboxEntry("x", lambda raw: raw, status="discovered")])
        with self.assertRaises(ValueError):
            ToolboxRegistry([
                ToolboxEntry("x", lambda raw: raw),
                ToolboxEntry("x", lambda raw: raw),
            ])


if __name__ == "__main__":
    unittest.main()
