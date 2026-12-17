import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from automation.agent_coordinator import SubtaskSpec
from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from core.planner import Planner

from automation.specialist_catalog import specialist_catalog
from automation.local_worker_runtime import (
    LOCAL_OPERATOR_ACTOR,
    WORKER_SERVICE_ACTOR,
    build_local_worker_runtime as _build_local_worker_runtime,
)


def build_local_worker_runtime(workspace, provider=None, **kwargs):
    """Test helper: compose a real governance registry unless one is supplied."""
    if kwargs.get("activation_registry") is None:
        if provider is None:
            raise ValueError("test helper requires a provider for registry composition")
        hosted = build_hosted_specialist_runtime(
            workspace, SimpleNamespace(provider=provider),
        )
        kwargs["activation_registry"] = hosted.activation_registry
        kwargs.setdefault("health_store", hosted.health_store)
    return _build_local_worker_runtime(workspace, provider, **kwargs)



class FakeProvider:
    def __init__(self):
        self.prompts = []

    def is_available(self):
        return True

    def generate(self, prompt):
        self.prompts.append(prompt)
        return "bounded specialist output"


class LocalWorkerRuntimeTests(unittest.TestCase):
    def test_factory_rejects_missing_activation_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "activation_registry_required"):
                _build_local_worker_runtime(directory, FakeProvider())

    def test_factory_shares_runtime_and_builds_all_specialists(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(Path(directory), FakeProvider())
            self.assertIs(built.supervisor.runtime, built.runtime)
            self.assertEqual(built.operator_actor_id, LOCAL_OPERATOR_ACTOR)
            self.assertEqual(
                set(built.supervisor.worker.handlers),
                {"research", "coding", "testing", "reporting"}
                | {item.agent_id for item in specialist_catalog()},
            )
            self.assertTrue((Path(directory) / "yuki_tasks.sqlite3").exists())

    def test_local_worker_uses_shared_approved_activation_and_fails_closed_when_inactive(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider()
            hosted = build_hosted_specialist_runtime(
                directory, SimpleNamespace(provider=provider),
            )
            built = build_local_worker_runtime(
                directory, provider=provider,
                activation_registry=hosted.activation_registry,
                health_store=hosted.health_store,
            )
            self.assertIs(built.supervisor.worker.activation_registry, hosted.activation_registry)
            self.assertIs(built.supervisor.agent_health_store, hosted.health_store)
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="inactive-specialist-plan",
                subtasks=[SubtaskSpec(
                    "research", "Collect public sources", ("research",),
                )],
            )
            plan = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            task = built.runtime.get(
                actor_id=LOCAL_OPERATOR_ACTOR, task_id=plan.subtasks[0].task_id,
            )
            built.runtime.approve(
                actor_id=LOCAL_OPERATOR_ACTOR, task_id=task.run_id,
                session_id=built.approval_session_id, expected_version=task.version,
            )
            result = built.supervisor.worker.run_once()
            self.assertEqual(result.state, "failed")
            self.assertEqual(result.error_code, "agent_activation_required")
            self.assertEqual(provider.prompts, [])

    def test_web_approved_activation_is_shared_with_separate_local_runtime_instance(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider()
            adapter = SimpleNamespace(provider=provider)
            web_runtime = build_hosted_specialist_runtime(directory, adapter)
            submitted = web_runtime.manifest_store.submit(
                owner_id="admin", manifest={
                    "agent_id": "research", "name": "Yuki Research Generalist",
                    "version": "1.0.0", "capabilities": ["research"],
                    "action": "emit", "permissions": [],
                },
            )
            approved = web_runtime.manifest_store.review(
                reviewer_id="admin", agent_id="research", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            web_runtime.activation_registry.activate(
                actor_id="admin", agent_id="research", version="1.0.0",
                expected_digest=approved["digest"],
            )

            local_control_plane = build_hosted_specialist_runtime(directory, adapter)
            self.assertIsNotNone(
                local_control_plane.activation_registry.resolve(agent_id="research"),
            )
            local = build_local_worker_runtime(
                directory, provider=provider,
                activation_registry=local_control_plane.activation_registry,
                health_store=local_control_plane.health_store,
            )
            plan = local.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="shared-approved-specialist",
                subtasks=[SubtaskSpec(
                    "research", "Collect public sources", ("research",),
                )],
            )
            plan = local.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            task = local.runtime.get(
                actor_id=LOCAL_OPERATOR_ACTOR, task_id=plan.subtasks[0].task_id,
            )
            local.runtime.approve(
                actor_id=LOCAL_OPERATOR_ACTOR, task_id=task.run_id,
                session_id=local.approval_session_id, expected_version=task.version,
            )
            result = local.supervisor.worker.run_once()
            self.assertEqual(result.state, "succeeded")
            self.assertEqual(len(provider.prompts), 1)

    def test_local_runtime_accepts_per_specialist_provider_preferences(self):
        class RoutedManager:
            def __init__(self):
                self.selected = FakeProvider()
                self.calls = []
            def create_selected_adapter(self):
                return self.selected
            def create_routed_adapter(self, *, required, preference, allow_cloud):
                self.calls.append((required, preference, allow_cloud))
                return FakeProvider()

        manager = RoutedManager()
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory,
                provider_manager=manager,
                provider_preferences={
                    "research": ("ollama",),
                    "coding": ("openai",),
                },
                allow_cloud=True,
            )
            self.assertEqual(
                set(built.supervisor.worker.handlers),
                {"research", "coding", "testing", "reporting"}
                | {item.agent_id for item in specialist_catalog()},
            )
            self.assertEqual(manager.calls, [
                (("text",), ("ollama",), True),
                (("text",), ("openai",), True),
            ])

    def test_local_runtime_requires_cloud_opt_in_for_selected_cloud_provider(self):
        class CloudManager:
            def __init__(self):
                self.calls = []

            def current(self):
                return type("ProviderSelection", (), {"name": "openai"})()

            def create_selected_adapter(self):
                return FakeProvider()

            def create_routed_adapter(self, *, required, preference, allow_cloud):
                self.calls.append((required, preference, allow_cloud))
                if "openai" in preference and not allow_cloud:
                    raise LookupError("cloud provider requires explicit opt-in")
                return FakeProvider()

        manager = CloudManager()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(LookupError):
                build_local_worker_runtime(directory, provider_manager=manager)
            built = build_local_worker_runtime(
                directory, provider_manager=manager, allow_cloud=True,
            )
            self.assertEqual(
                set(built.supervisor.worker.handlers),
                {"research", "coding", "testing", "reporting"}
                | {item.agent_id for item in specialist_catalog()},
            )
            self.assertTrue(all(call[2] is True for call in manager.calls[-4:]))

    def test_local_runtime_rejects_ambiguous_provider_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                build_local_worker_runtime(directory)
            with self.assertRaises(ValueError):
                build_local_worker_runtime(
                    directory, FakeProvider(), provider_manager=object(),
                )
            with self.assertRaises(ValueError):
                build_local_worker_runtime(
                    directory, FakeProvider(), provider_preferences={"research": ("ollama",)},
                )

    def test_operator_approval_is_allowed_and_session_is_ephemeral(self):
        with tempfile.TemporaryDirectory() as directory:
            first = build_local_worker_runtime(directory, FakeProvider())
            second = build_local_worker_runtime(directory, FakeProvider())
            self.assertTrue(first.runtime._allowed(
                LOCAL_OPERATOR_ACTOR, "task:approve", "task-1",
            ))
            self.assertNotEqual(first.approval_session_id, second.approval_session_id)
            self.assertGreaterEqual(len(first.approval_session_id), 32)

    def test_local_operator_can_cancel_a_plan_through_authorized_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="local-plan-cancel",
                subtasks=[SubtaskSpec("research", "Collect public sources", ("research",))],
            )
            plan = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            task_id = plan.subtasks[0].task_id
            cancelled = built.coordinator.cancel_plan(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            self.assertEqual(cancelled.subtasks[0].status, "cancelled")
            self.assertEqual(
                built.runtime.get(actor_id=LOCAL_OPERATOR_ACTOR, task_id=task_id).state,
                "cancelled",
            )

    def test_operator_can_list_but_unknown_actor_is_denied(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            self.assertEqual(
                built.runtime.list_task_summaries(actor_id=LOCAL_OPERATOR_ACTOR),
                [],
            )
            with self.assertRaises(PermissionError):
                built.runtime.list_task_summaries(actor_id="untrusted-user")

    def test_worker_service_is_not_granted_operator_listing(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            with self.assertRaises(PermissionError):
                built.runtime.list_task_summaries(actor_id=WORKER_SERVICE_ACTOR)

    def test_coordinator_dispatches_to_matching_provider_specialist_but_requires_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="local-coordinator-test",
                subtasks=[
                    SubtaskSpec(
                        subtask_id="research-brief",
                        description="Summarize the supplied requirements",
                        required_capabilities=("research",),
                    )
                ],
            )
            plan = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            subtask = plan.subtasks[0]
            self.assertEqual(subtask.agent_id, "research")
            self.assertIsNotNone(subtask.task_id)
            task = built.runtime.get(
                actor_id=LOCAL_OPERATOR_ACTOR, task_id=subtask.task_id,
            )
            self.assertEqual(task.state, "queued")
            self.assertIsNone(built.supervisor.worker.run_once())
            self.assertEqual(
                built.runtime.get(
                    actor_id=LOCAL_OPERATOR_ACTOR, task_id=subtask.task_id,
                ).state,
                "queued",
            )


    def test_natural_language_plan_routes_into_local_specialist_dag(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            proposed = Planner(max_steps=10).decompose(
                "Research and build a secure app, then test and report results"
            )
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="planner-integration",
                subtasks=[
                    SubtaskSpec(
                        subtask_id=item.task_id,
                        description=item.description,
                        required_capabilities=item.required_capabilities,
                        depends_on=item.depends_on,
                        requires_approval=item.requires_approval,
                    )
                    for item in proposed
                ],
            )
            plan = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            by_id = {item.subtask_id: item for item in plan.subtasks}
            self.assertEqual(by_id["research"].agent_id, "research")
            self.assertIsNotNone(by_id["research"].task_id)
            self.assertIsNone(by_id["implementation"].task_id)
            self.assertIsNone(by_id["verification"].task_id)
            self.assertIsNone(by_id["summary"].task_id)
            self.assertEqual(by_id["implementation"].depends_on, ("research",))

    def test_local_supervisor_uses_bounded_parallelism(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider(), max_workers=3)
            self.assertEqual(built.supervisor.max_workers, 3)
            with self.assertRaises(ValueError):
                build_local_worker_runtime(directory, FakeProvider(), max_workers=5)

    def test_cycle_limit_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                build_local_worker_runtime(
                    directory, FakeProvider(), max_tasks_per_cycle=11,
                )


if __name__ == "__main__":
    unittest.main()
