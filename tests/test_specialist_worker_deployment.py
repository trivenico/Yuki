import tempfile
import unittest
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_health import AgentHealthStore
from automation.specialist_worker_deployment import build_specialist_worker_deployment
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class FakeStopEvent:
    def __init__(self):
        self.stopped = False

    def set(self):
        self.stopped = True


class FakeHandle:
    def __init__(self, event):
        self.event = event

    def is_alive(self):
        return not self.event.stopped

    def join(self, timeout):
        pass


class FakeProcessAdapter:
    def __init__(self):
        self.started = []

    def create_stop_event(self):
        return FakeStopEvent()

    def start(self, target, *, stop_event, worker_id):
        self.started.append((target, worker_id))
        return FakeHandle(stop_event)


class SpecialistWorkerDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite"))
        self.registry = AgentActivationRegistry(
            str(root / "activation.sqlite"), self.catalog,
            {"research": TrustedHandlerBinding(
                lambda value: value, frozenset({"research"}), frozenset(),
            )},
        )
        submitted = self.catalog.submit(owner_id="owner", manifest={
            "agent_id": "research", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        })
        approved = self.catalog.review(
            reviewer_id="admin", agent_id="research", version="1.0.0",
            expected_digest=submitted["digest"], approve=True,
        )
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=approved["digest"],
        )
        self.runtime = TaskRuntime(
            WorkflowRunStore(str(root / "tasks.sqlite")),
            authorize=lambda *_args: True,
        )
        self.health = AgentHealthStore(str(root / "health.sqlite"))
        self.adapter = FakeProcessAdapter()

    def test_composition_shares_activation_registry_and_health_store(self):
        deployment = build_specialist_worker_deployment(
            runtime=self.runtime, worker_id="research-worker",
            service_actor_id="worker", handlers={"research": lambda value: value},
            activation_registry=self.registry, agent_health_store=self.health,
            process_adapter=self.adapter,
        )
        self.assertIs(deployment.worker.activation_registry, self.registry)
        self.assertIs(deployment.supervisor.agent_health_store, self.health)
        self.assertIs(deployment.supervisor.worker, deployment.worker)
        self.assertEqual(deployment.worker.lease_seconds, 60)
        self.assertGreater(deployment.worker.heartbeat_interval_seconds, 0)
        self.assertLess(deployment.worker.heartbeat_interval_seconds, 60)
        self.assertEqual(deployment.health()["status"], "not_managed")
        self.assertEqual(self.adapter.started, [])

    def test_start_and_stop_are_explicit(self):
        deployment = build_specialist_worker_deployment(
            runtime=self.runtime, worker_id="research-worker",
            service_actor_id="worker", handlers={"research": lambda value: value},
            activation_registry=self.registry, agent_health_store=self.health,
            process_adapter=self.adapter,
        )
        self.assertEqual(deployment.start()["status"], "running")
        self.assertEqual(len(self.adapter.started), 1)
        self.assertEqual(deployment.stop()["status"], "stopped")

    def test_composition_rejects_non_callable_host_handlers(self):
        with self.assertRaisesRegex(ValueError, "handlers_invalid"):
            build_specialist_worker_deployment(
                runtime=self.runtime, worker_id="research-worker",
                service_actor_id="worker", handlers={"research": "not-callable"},
                activation_registry=self.registry, agent_health_store=self.health,
                process_adapter=self.adapter,
            )
        self.assertEqual(self.adapter.started, [])

    def test_composition_rejects_inactive_agent_before_adapter_is_called(self):
        self.registry.deactivate(
            actor_id="admin", agent_id="research", expected_version="1.0.0",
            expected_digest=self.catalog.get(agent_id="research", version="1.0.0")["digest"],
        )
        with self.assertRaisesRegex(ValueError, "agent_not_activatable"):
            build_specialist_worker_deployment(
                runtime=self.runtime, worker_id="research-worker",
                service_actor_id="worker", handlers={"research": lambda value: value},
                activation_registry=self.registry, agent_health_store=self.health,
                process_adapter=self.adapter,
            )
        self.assertEqual(self.adapter.started, [])


if __name__ == "__main__":
    unittest.main()
