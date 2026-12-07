import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_health import AgentHealthStore
from automation.specialist_worker_deployment import (
    SpecialistWorkerFleet, WorkerFleetStartupError, build_specialist_worker_deployment,
)
from automation.worker_host_bootstrap import start_posix_worker_fleet
from automation.worker_fleet_audit import WorkerFleetAuditStore
from automation.worker_fleet_observability import (
    start_worker_fleet_with_report, stop_worker_fleet_with_report,
    worker_fleet_health_report,
)
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class FakeStopEvent:
    def __init__(self):
        self.stopped = False

    def set(self):
        self.stopped = True

    def is_set(self):
        return self.stopped

    def wait(self, timeout):
        return self.stopped


class FakeReadyEvent:
    def __init__(self):
        self.ready = False

    def set(self):
        self.ready = True

    def wait(self, timeout):
        return self.ready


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
        self.fail_worker_id = None

    def create_stop_event(self):
        return FakeStopEvent()

    def create_ready_event(self):
        return FakeReadyEvent()

    def start(self, target, *, stop_event, ready_event, worker_id):
        if worker_id == self.fail_worker_id:
            raise RuntimeError("simulated_start_failure")
        self.started.append((target, worker_id))
        ready_event.set()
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


    def _build_deployment(self, worker_id):
        return build_specialist_worker_deployment(
            runtime=self.runtime, worker_id=worker_id,
            service_actor_id="worker", handlers={"research": lambda value: value},
            activation_registry=self.registry, agent_health_store=self.health,
            process_adapter=self.adapter,
        )

    def test_fleet_starts_and_stops_in_declared_and_reverse_order(self):
        first = self._build_deployment("research-a")
        second = self._build_deployment("research-b")
        fleet = SpecialistWorkerFleet((first, second))
        self.assertEqual([item["status"] for item in fleet.start_all()], ["running", "running"])
        self.assertEqual([item[1] for item in self.adapter.started], ["research-a", "research-b"])
        stopped = fleet.stop_all()
        self.assertEqual([item["worker_id"] for item in stopped], ["research-b", "research-a"])
        self.assertTrue(all(item["status"] == "stopped" for item in stopped))

    def test_fleet_start_failure_cooperatively_stops_prior_workers(self):
        first = self._build_deployment("research-a")
        second = self._build_deployment("research-b")
        self.adapter.fail_worker_id = "research-b"
        fleet = SpecialistWorkerFleet((first, second))
        with self.assertRaises(WorkerFleetStartupError) as raised:
            fleet.start_all()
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

    def test_posix_bootstrap_rejects_non_posix_adapter_before_start(self):
        deployment = self._build_deployment("research-a")
        fleet = SpecialistWorkerFleet((deployment,))
        with self.assertRaisesRegex(TypeError, "posix_worker_adapter_required"):
            start_posix_worker_fleet(fleet)
        self.assertEqual(self.adapter.started, [])

    def test_posix_bootstrap_rejects_multithreaded_host_before_start(self):
        from automation.posix_multiprocessing_worker_adapter import PosixMultiprocessingWorkerAdapter
        deployment = build_specialist_worker_deployment(
            runtime=self.runtime, worker_id="research-a",
            service_actor_id="worker", handlers={"research": lambda value: value},
            activation_registry=self.registry, agent_health_store=self.health,
            process_adapter=PosixMultiprocessingWorkerAdapter(),
        )
        fleet = SpecialistWorkerFleet((deployment,))
        with patch("automation.worker_host_bootstrap.threading.active_count", return_value=2):
            with self.assertRaisesRegex(RuntimeError, "single_threaded_main"):
                start_posix_worker_fleet(fleet)
        self.assertEqual(deployment.health()["status"], "not_managed")

    def test_fleet_preflight_prevents_partial_start_when_activation_revoked(self):
        first = self._build_deployment("research-a")
        second = self._build_deployment("research-b")
        self.registry.deactivate(
            actor_id="admin", agent_id="research", expected_version="1.0.0",
            expected_digest=self.catalog.get(agent_id="research", version="1.0.0")["digest"],
        )
        fleet = SpecialistWorkerFleet((first, second))
        with self.assertRaisesRegex(ValueError, "agent_not_activatable"):
            fleet.start_all()
        self.assertEqual(self.adapter.started, [])

    def test_lifecycle_reports_capture_start_and_shutdown_outcomes(self):
        fleet = SpecialistWorkerFleet((self._build_deployment("research-a"), self._build_deployment("research-b")))
        started = start_worker_fleet_with_report(fleet)
        self.assertEqual(started.outcome, "started")
        self.assertEqual(started.started_worker_ids, ("research-a", "research-b"))
        self.assertEqual(worker_fleet_health_report(fleet).status, "running")
        stopped = stop_worker_fleet_with_report(fleet)
        self.assertEqual(stopped.outcome, "stopped")
        self.assertEqual(stopped.stopped_worker_ids, ("research-b", "research-a"))
        self.assertEqual(worker_fleet_health_report(fleet).status, "stopped")
        self.assertEqual(stopped.as_dict()["operation"], "stop")

    def test_lifecycle_report_surfaces_unresolved_startup_rollback(self):
        fleet = SpecialistWorkerFleet((self._build_deployment("research-a"), self._build_deployment("research-b")))
        self.adapter.fail_worker_id = "research-b"
        report = start_worker_fleet_with_report(fleet)
        self.assertEqual(report.outcome, "failed_rolled_back")
        self.assertEqual(report.started_worker_ids, ("research-a",))
        self.assertEqual(report.stopped_worker_ids, ("research-a",))
        self.assertEqual(report.unresolved_worker_ids, ())
        self.assertEqual(report.as_dict()["outcome"], "failed_rolled_back")

    def test_lifecycle_report_persists_to_audit_store(self):
        fleet = SpecialistWorkerFleet((self._build_deployment("research-a"),))
        audit = WorkerFleetAuditStore(str(Path(self.tmp.name) / "fleet-audit.sqlite"))
        started = start_worker_fleet_with_report(fleet, audit_store=audit)
        stopped = stop_worker_fleet_with_report(fleet, audit_store=audit)
        self.assertTrue(started.audit_recorded)
        self.assertTrue(stopped.audit_recorded)
        self.assertEqual(audit.verify_integrity()["verified_entries"], 2)
        events = audit.list_events()
        self.assertEqual([event["operation"] for event in events], ["start", "stop"])

    def test_audit_failure_does_not_repeat_lifecycle_side_effect(self):
        fleet = SpecialistWorkerFleet((self._build_deployment("research-a"),))

        class BrokenAuditStore:
            def append(self, **_kwargs):
                raise OSError("storage unavailable")

        report = start_worker_fleet_with_report(fleet, audit_store=BrokenAuditStore())
        self.assertFalse(report.audit_recorded)
        self.assertEqual(report.audit_error_code, "audit_write_failed")
        self.assertEqual(len(self.adapter.started), 1)
        self.assertEqual(fleet.health()[0]["status"], "running")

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
