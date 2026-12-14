import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.agent_health import AgentHealthStore
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.desktop_worker_runtime import (
    DESKTOP_WORKER_ACTOR,
    authorize_desktop_task_action,
    build_desktop_worker_runtime,
)
from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from automation.provider_health import ProviderHealthStore
from automation.specialist_catalog import build_specialist_agents
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class FakeProvider:
    def is_available(self):
        return True

    def generate(self, prompt):
        return "bounded output"


class DesktopWorkerRuntimeTests(unittest.TestCase):
    def test_worker_uses_shared_runtime_and_hosted_activation_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            provider = FakeProvider()
            manager = SimpleNamespace(current_selection=lambda: ("local", provider))
            provider_runtime = SimpleNamespace(
                manager=manager, adapter=provider,
                health_store=ProviderHealthStore(str(root / "provider-health.sqlite3")),
            )
            hosted = build_hosted_specialist_runtime(root, provider_runtime)
            runtime = TaskRuntime(
                WorkflowRunStore(str(root / "desktop-tasks.sqlite3")),
                authorize=lambda actor, action, resource: authorize_desktop_task_action(
                    actor, action, resource,
                    user_authorizer=lambda user, _action, _resource: user == "desktop-user",
                ),
            )
            workers = build_desktop_worker_runtime(
                runtime, provider_runtime, hosted, root,
                owner_id_provider=lambda: "desktop-user",
            )
            self.assertIs(workers.supervisor.runtime, runtime)
            self.assertIs(workers.supervisor.worker.runtime, runtime)
            self.assertEqual(workers.supervisor.max_workers, 1)
            self.assertEqual(workers.supervisor.max_tasks_per_cycle, 3)
            self.assertIs(workers.supervisor.worker.activation_registry, hosted.activation_registry)
            self.assertIs(workers.supervisor.agent_health_store, hosted.health_store)
            self.assertEqual(
                set(workers.supervisor.worker.handlers),
                {"research", "coding", "testing", "reporting"}
                | {agent.agent_id for agent in build_specialist_agents()},
            )
            self.assertEqual(workers.supervisor.worker._current_claim_owner(), "desktop-user")
            self.assertTrue((root / "provider-health.sqlite3").exists())

    def test_worker_identity_cannot_approve_or_mutate_user_tasks(self):
        user_authorizer = lambda actor, action, resource: (
            actor == "desktop-user" and action == "task:list"
        )
        self.assertTrue(authorize_desktop_task_action(
            DESKTOP_WORKER_ACTOR, "task:complete", "task-1",
            user_authorizer=user_authorizer,
        ))
        self.assertTrue(authorize_desktop_task_action(
            DESKTOP_WORKER_ACTOR, "task:lease:renew", "task-1",
            user_authorizer=user_authorizer,
        ))
        self.assertFalse(authorize_desktop_task_action(
            DESKTOP_WORKER_ACTOR, "task:approve", "task-1",
            user_authorizer=user_authorizer,
        ))
        self.assertFalse(authorize_desktop_task_action(
            DESKTOP_WORKER_ACTOR, "task:create", "",
            user_authorizer=user_authorizer,
        ))
        self.assertFalse(authorize_desktop_task_action(
            "forged-worker", "task:complete", "task-1",
            user_authorizer=user_authorizer,
        ))
        self.assertTrue(authorize_desktop_task_action(
            "desktop-user", "task:list", "",
            user_authorizer=user_authorizer,
        ))
        self.assertFalse(authorize_desktop_task_action(
            "desktop-user", "task:complete", "task-1",
            user_authorizer=user_authorizer,
        ))

    def test_desktop_worker_rejects_invalid_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            provider = FakeProvider()
            manager = SimpleNamespace(current_selection=lambda: ("local", provider))
            provider_runtime = SimpleNamespace(
                manager=manager, adapter=provider,
                health_store=ProviderHealthStore(str(root / "provider-health.sqlite3")),
            )
            hosted = build_hosted_specialist_runtime(root, provider_runtime)
            runtime = TaskRuntime(WorkflowRunStore(str(root / "tasks.sqlite3")))
            with self.assertRaises(ValueError):
                build_desktop_worker_runtime(
                    runtime, provider_runtime, hosted, root,
                    owner_id_provider=lambda: "desktop-user",
                    max_tasks_per_cycle=4,
                )


    def test_desktop_plan_requires_activation_and_exact_session_approval_before_worker_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            provider = FakeProvider()
            manager = SimpleNamespace(current_selection=lambda: ("local", provider))
            provider_health = ProviderHealthStore(str(root / "provider-health.sqlite3"))
            provider_health.record_probe(provider_id="local", available=True)
            provider_runtime = SimpleNamespace(
                manager=manager, adapter=provider, health_store=provider_health,
            )
            hosted = build_hosted_specialist_runtime(root, provider_runtime)
            task_runtime = TaskRuntime(
                WorkflowRunStore(str(root / "desktop-tasks.sqlite3")),
                authorize=lambda actor, action, resource: authorize_desktop_task_action(
                    actor, action, resource,
                    user_authorizer=lambda user, _action, _resource: user == "desktop-user",
                ),
            )
            coordinator = SpecialistAgentCoordinator(
                task_runtime,
                str(root / "desktop-tasks.sqlite3"),
                [SpecialistAgent("research", "Research specialist", frozenset({"research"}), "emit")],
                authorize=lambda actor, action, resource: actor == "desktop-user",
            )
            workers = build_desktop_worker_runtime(
                task_runtime, provider_runtime, hosted, root,
                owner_id_provider=lambda: "desktop-user",
            )

            submitted = hosted.manifest_store.submit(owner_id="desktop-user", manifest={
                "agent_id": "research", "name": "Research specialist", "version": "1.0.0",
                "capabilities": ["research"], "action": "emit", "permissions": [],
            })
            approved_manifest = hosted.manifest_store.review(
                reviewer_id="admin", agent_id="research", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            hosted.activation_registry.activate(
                actor_id="admin", agent_id="research", version="1.0.0",
                expected_digest=approved_manifest["digest"],
            )

            plan = coordinator.submit(
                actor_id="desktop-user",
                idempotency_key="desktop-e2e-research",
                subtasks=[SubtaskSpec(
                    "research-task", "Research the approved desktop task",
                    ("research",), requires_approval=True,
                )],
            )
            plan = coordinator.advance(actor_id="desktop-user", plan_id=plan.plan_id)
            task_id = plan.subtasks[0].task_id
            self.assertIsNotNone(task_id)

            # An active manifest is not a substitute for the user's exact task approval.
            idle_report = workers.supervisor.run_cycle()
            self.assertEqual(idle_report.processed_count, 0)
            queued = task_runtime.get(actor_id="desktop-user", task_id=task_id)
            self.assertEqual(queued.state, "queued")
            self.assertNotIn("task.approved", [event.kind for event in task_runtime.events(actor_id="desktop-user", task_id=task_id)])

            approved_task = task_runtime.approve(
                actor_id="desktop-user", task_id=task_id,
                session_id="desktop-session", expected_version=queued.version,
            )
            self.assertEqual(approved_task.state, "queued")
            self.assertIn("task.approved", [event.kind for event in task_runtime.events(actor_id="desktop-user", task_id=task_id)])

            report = workers.supervisor.run_cycle()
            completed = task_runtime.get(actor_id="desktop-user", task_id=task_id)
            self.assertEqual(completed.state, "succeeded")
            self.assertEqual(completed.result["execution"], "text-only")
            self.assertEqual(completed.result["specialist"], "research")
            self.assertIn("bounded output", completed.result["output"])
            self.assertIsNotNone(report)

if __name__ == "__main__":
    unittest.main()
