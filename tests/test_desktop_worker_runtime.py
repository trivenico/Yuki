import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from automation.desktop_worker_runtime import (
    DESKTOP_WORKER_ACTOR,
    authorize_desktop_task_action,
    build_desktop_worker_runtime,
)
from automation.specialist_catalog import build_specialist_agents
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class FakeProviderManager:
    def create_selected_adapter(self):
        raise AssertionError("provider adapter construction is patched in this test")


class DesktopWorkerRuntimeTests(unittest.TestCase):
    def test_worker_supervisor_uses_the_existing_desktop_task_runtime(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = str(Path(temporary) / "tasks.sqlite3")
            runtime = TaskRuntime(
                WorkflowRunStore(database),
                authorize=lambda actor, action, resource: actor == "desktop-user",
            )
            family_handlers = {
                name: (lambda request, _name=name: f"{_name}: {request}")
                for name in ("research", "coding", "testing", "reporting")
            }
            with patch(
                "automation.desktop_worker_runtime.build_handlers_from_provider_manager",
                return_value=family_handlers,
            ) as build_handlers:
                workers = build_desktop_worker_runtime(
                    runtime, FakeProviderManager(), temporary,
                    owner_id_provider=lambda: "desktop-user",
                )

            self.assertIs(workers.supervisor.runtime, runtime)
            self.assertIs(workers.supervisor.worker.runtime, runtime)
            self.assertEqual(workers.supervisor.max_tasks_per_cycle, 3)
            self.assertEqual(workers.supervisor.max_workers, 1)
            self.assertEqual(workers.supervisor.worker.owner_id_provider(), "desktop-user")
            self.assertIs(
                workers.supervisor.worker.activation_registry,
                workers.activation_registry,
            )
            self.assertIs(workers.activation_registry.catalog, workers.manifest_store)
            self.assertIsNone(
                workers.activation_registry.resolve(agent_id="yuki_competitor_analysis")
            )
            specialist = next(
                agent for agent in build_specialist_agents()
                if agent.agent_id == "yuki_competitor_analysis"
            )
            pending = workers.manifest_store.submit(
                owner_id="admin",
                manifest={
                    "agent_id": specialist.agent_id,
                    "name": specialist.name,
                    "version": "1.0.0",
                    "capabilities": sorted(specialist.capabilities),
                    "action": specialist.action,
                    "permissions": [],
                },
            )
            reviewed = workers.manifest_store.review(
                reviewer_id="admin", agent_id=specialist.agent_id,
                version="1.0.0", expected_digest=pending["digest"],
                approve=True,
            )
            workers.activation_registry.activate(
                actor_id="admin", agent_id=specialist.agent_id,
                version="1.0.0", expected_digest=reviewed["digest"],
            )
            self.assertIsNotNone(
                workers.activation_registry.resolve(agent_id=specialist.agent_id)
            )
            self.assertTrue(
                Path(workers.manifest_store.database_path).samefile(
                    Path(temporary) / "hosted-specialist-manifests.sqlite3"
                )
            )
            self.assertEqual(
                workers.supervisor.worker.handlers.keys(),
                set(family_handlers) | {
                    agent.agent_id
                    for agent in build_specialist_agents()
                },
            )
            build_handlers.assert_called_once()
            self.assertFalse(build_handlers.call_args.kwargs["allow_cloud"])
            self.assertIs(
                build_handlers.call_args.kwargs["provider_health_store"],
                workers.provider_health_store,
            )
            self.assertTrue(Path(workers.provider_health_store.database_path).exists())

    def test_worker_service_identity_is_limited_to_internal_lifecycle_actions(self):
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


if __name__ == "__main__":
    unittest.main()
