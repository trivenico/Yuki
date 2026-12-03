"""Tests for the explicit tenant task -> harness -> Toolbox -> agent loop adapter."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from automation.task_runtime import TaskRecord, TaskRuntime
from automation.task_agent_handler import TaskAgentHandler
from core.task_harness import TaskHarness, TaskBudget
from core.task_toolbox import TaskToolboxSession, ToolboxRegistry
from providers.agent_adapter import ProviderAgentAdapter


class Policy:
    def authorize_tool(self, name):
        return False


class FakeProvider:
    def __init__(self, response=None):
        self.response = response or {
            "text": "completed result",
            "tool_calls": {"tool_calls": []},
        }
        self.received = None

    def generate_chat(self, *, messages, tools, tool_choice):
        self.received = (messages, tools, tool_choice)
        return self.response


def make_task():
    return TaskRecord(
        task_id="task-agent-1",
        name="agent-research-job",
        state="running",
        steps=[{"action": "emit", "argument": "Research the topic"}],
        result=None,
        error_code=None,
        version=3,
        attempts=2,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        lease_owner="worker-1",
        lease_expires_at=(datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(),
    )


class TaskAgentHandlerTests(unittest.TestCase):
    def runtime(self, task=None):
        runtime = object.__new__(TaskRuntime)
        runtime.record = task or make_task()
        runtime.get = lambda **_kwargs: runtime.record
        return runtime

    def harness_factory(self, task):
        return TaskHarness(
            task_id=task.task_id,
            goal="Research the topic",
            domain="research",
            base_harness_id="trusted-research-v1",
            component_refs=(),
            tool_scope=(),
            verifier_ids=("result_check",),
            budget=TaskBudget(max_model_turns=2, max_tool_calls=2, max_duration_seconds=10),
        )

    def toolbox_factory(self, harness, runtime, guard):
        return TaskToolboxSession(
            harness,
            ToolboxRegistry([]),
            trusted_policy=Policy(),
            invocation_guard=guard,
        )

    def test_runs_provider_through_bounded_loop_and_task_toolbox(self):
        task = make_task()
        runtime = self.runtime(task)
        provider = FakeProvider()
        handler = TaskAgentHandler(
            provider=provider,
            harness_factory=self.harness_factory,
            toolbox_factory=self.toolbox_factory,
            tool_definitions=(),
        )
        output = handler.run_task(
            task=task, runtime=runtime,
            service_actor_id="worker-service", worker_id="worker-1",
        )
        self.assertEqual(output, "completed result")
        self.assertEqual(provider.received[0][-1]["content"], "Research the topic")
        self.assertEqual(provider.received[1], [])
        self.assertEqual(provider.received[2], "auto")

    def test_rejects_harness_for_another_task(self):
        task = make_task()
        runtime = self.runtime(task)
        handler = TaskAgentHandler(
            provider=FakeProvider(),
            harness_factory=lambda _: self.harness_factory(make_task().__class__(
                **{**make_task().__dict__, "task_id": "foreign-task"}
            )),
            toolbox_factory=self.toolbox_factory,
            tool_definitions=(),
        )
        with self.assertRaisesRegex(TypeError, "matching TaskHarness"):
            handler.run_task(
                task=task, runtime=runtime,
                service_actor_id="worker-service", worker_id="worker-1",
            )

    def test_requires_toolbox_to_share_exact_live_guard(self):
        task = make_task()
        runtime = self.runtime(task)
        handler = TaskAgentHandler(
            provider=FakeProvider(),
            harness_factory=self.harness_factory,
            toolbox_factory=lambda harness, runtime, guard: TaskToolboxSession(
                harness, ToolboxRegistry([]), trusted_policy=Policy()
            ),
            tool_definitions=(),
        )
        with self.assertRaisesRegex(PermissionError, "live invocation guard"):
            handler.run_task(
                task=task, runtime=runtime,
                service_actor_id="worker-service", worker_id="worker-1",
            )

    def test_stops_if_claim_is_lost_before_agent_execution(self):
        task = make_task()
        runtime = self.runtime(task)
        task_handler = TaskAgentHandler(
            provider=FakeProvider(),
            harness_factory=self.harness_factory,
            toolbox_factory=self.toolbox_factory,
            tool_definitions=(),
        )
        runtime.record = TaskRecord(
            **{**task.__dict__, "lease_owner": "replacement-worker"}
        )
        with self.assertRaises(PermissionError):
            task_handler.run_task(
                task=task, runtime=runtime,
                service_actor_id="worker-service", worker_id="worker-1",
            )


if __name__ == "__main__":
    unittest.main()
