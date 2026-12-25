import tempfile
import unittest
from threading import Event
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_health import AgentHealthStore
from automation.specialist_worker_deployment import (
    SpecialistWorkerFleet, WorkerFleetStartupError, build_specialist_worker_deployment,
)
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class FakeStopEvent:
    def __init__(self):
        self._event = Event()

    @property
    def stopped(self):
        return self._event.is_set()

    def set(self):
        self._event.set()

    def is_set(self):
        return self._event.is_set()

    def wait(self, timeout=None):
        return self._event.wait(timeout)


class FakeHandle:
    def __init__(self, event):
        self.event = event

    def is_alive(self):
        return not self.event.stopped

    def join(self, timeout):
        return None


class FakeProcessAdapter:
    def __init__(self):
        self.started = []
        self.fail_worker_id = None

    def create_stop_event(self):
        return FakeStopEvent()

    def create_ready_event(self):
        from threading import Event
        return Event()

    def start(self, target, *, stop_event, ready_event, worker_id):
        if worker_id == self.fail_worker_id:
            raise RuntimeError("simulated_start_failure")
        ready_event.set()
        self.started.append((target, worker_id))
        return FakeHandle(stop_event)


class SpecialistWorkerDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite"))
        self.registry = AgentActivationRegistry(
            str(root / "activation.sqlite"),
            self.catalog,
            {
                "research": TrustedHandlerBinding(
                    lambda value: value,
                    frozenset({"research"}),
                    frozenset(),
                )
            },
        )
        submitted = self.catalog.submit(
            owner_id="owner",
            manifest={
                "agent_id": "research",
                "name": "Research",
                "version": "1.0.0",
                "capabilities": ["research"],
                "action": "emit",
                "permissions": [],
            },
        )
        approved = self.catalog.review(
            reviewer_id="admin",
            agent_id="research",
            version="1.0.0",
            expected_digest=submitted["digest"],
            approve=True,
        )
        self.registry.activate(
            actor_id="admin",
            agent_id="research",
            version="1.0.0",
            expected_digest=approved["digest"],
        )
        self.runtime = TaskRuntime(
            WorkflowRunStore(str(root / "tasks.sqlite")),
            authorize=lambda *_args: True,
        )
        self.health = AgentHealthStore(str(root / "health.sqlite"))
        self.adapter = FakeProcessAdapter()

    def _build(self):
        return build_specialist_worker_deployment(
            runtime=self.runtime,
            worker_id="research-worker",
            service_actor_id="worker",
            handlers={"research": lambda value: value},
            activation_registry=self.registry,
            agent_health_store=self.health,
            process_adapter=self.adapter,
        )

    def test_composition_shares_dependencies_without_starting(self):
        deployment = self._build()
        self.assertIs(deployment.worker.activation_registry, self.registry)
        self.assertIs(deployment.supervisor.agent_health_store, self.health)
        self.assertIs(deployment.supervisor.worker, deployment.worker)
        self.assertEqual(deployment.health()["status"], "not_managed")
        self.assertEqual(self.adapter.started, [])

    def test_start_and_stop_are_explicit(self):
        deployment = self._build()
        self.assertEqual(deployment.start()["status"], "running")
        self.assertEqual(len(self.adapter.started), 1)
        self.assertEqual(deployment.stop()["status"], "stopped")

    def test_inactive_agent_is_rejected_before_adapter_call(self):
        self.registry.deactivate(
            actor_id="admin",
            agent_id="research",
            expected_version="1.0.0",
            expected_digest=self.catalog.get(
                agent_id="research", version="1.0.0"
            )["digest"],
        )
        with self.assertRaisesRegex(ValueError, "agent_not_activatable"):
            self._build()
        self.assertEqual(self.adapter.started, [])


    def _build_deployment(self, worker_id):
        return build_specialist_worker_deployment(
            runtime=self.runtime, worker_id=worker_id, service_actor_id="worker",
            handlers={"research": lambda value: value},
            activation_registry=self.registry, agent_health_store=self.health,
            process_adapter=self.adapter,
        )

    def test_fleet_starts_and_stops_in_declared_and_reverse_order(self):
        first = self._build_deployment("research-a")
        second = self._build_deployment("research-b")
        fleet = SpecialistWorkerFleet((first, second))
        started = fleet.start_all()
        self.assertEqual([item["status"] for item in started], ["running", "running"])
        self.assertEqual([item[1] for item in self.adapter.started], ["research-a", "research-b"])
        stopped = fleet.stop_all()
        self.assertEqual([item["worker_id"] for item in stopped], ["research-b", "research-a"])
        self.assertTrue(all(item["status"] == "stopped" for item in stopped))

    def test_fleet_start_failure_cooperatively_rolls_back_prior_workers(self):
        first = self._build_deployment("research-a")
        second = self._build_deployment("research-b")
        self.adapter.fail_worker_id = "research-b"
        with self.assertRaises(WorkerFleetStartupError) as raised:
            SpecialistWorkerFleet((first, second)).start_all()
        error = raised.exception
        self.assertEqual(error.failed_worker_id, "research-b")
        self.assertEqual(error.started_worker_ids, ("research-a",))
        self.assertEqual(error.stopped_worker_ids, ("research-a",))
        self.assertEqual(error.unresolved_worker_ids, ())
        self.assertEqual(first.health()["status"], "not_managed")

    def test_fleet_rejects_duplicate_worker_ids(self):
        first = self._build_deployment("research-a")
        second = self._build_deployment("research-a")
        with self.assertRaisesRegex(ValueError, "worker_fleet_duplicate_id"):
            SpecialistWorkerFleet((first, second))

    def test_fleet_preflight_prevents_partial_start_for_inactive_member(self):
        first = self._build_deployment("research-a")
        second = self._build_deployment("research-b")
        self.registry.deactivate(
            actor_id="admin", agent_id="research", expected_version="1.0.0",
            expected_digest=self.catalog.get(agent_id="research", version="1.0.0")["digest"],
        )
        with self.assertRaisesRegex(ValueError, "agent_not_activatable"):
            SpecialistWorkerFleet((first, second)).start_all()
        self.assertEqual(self.adapter.started, [])


if __name__ == "__main__":
    unittest.main()
