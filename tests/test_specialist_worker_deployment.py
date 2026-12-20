import tempfile
import threading
import unittest
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_health import AgentHealthStore
from dataclasses import replace

from automation.specialist_worker_deployment import (
    SpecialistWorkerFleet, WorkerFleetStartupError, build_specialist_worker_deployment,
)
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.authorization import AuthorizationDecision, Principal
from core.authorization_gateway import AuthorizationGateway
from core.delegation_authority import DelegationAuthority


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


class AllowPolicy:
    def authorize(self, request):
        return AuthorizationDecision(True, "decision-1", "policy-v1", "allowed")


class FakeVerifier:
    def verify(self, token, *, expected_audience, expected_task_id, expected_lease_generation, now):
        raise PermissionError("test verifier is not invoked during composition")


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
        database = str(root / "tasks.sqlite")
        store = WorkflowRunStore(database)
        delegations = DelegationAuthority(database)
        gateway = AuthorizationGateway(AllowPolicy(), audit=lambda *_args: None)
        self.runtime = TaskRuntime(
            store, authorization_gateway=gateway,
            principal_for_actor=lambda actor: Principal(
                actor, "service", tenant_id="tenant-1", agent_id="specialist-worker",
            ),
            policy_revision="policy-v1",
            workload_credential_verifier=FakeVerifier(),
            workload_audience="yuki-specialist-worker",
            delegation_authority=delegations,
            require_workload_delegation=True,
        )
        self.credential_provider = lambda action, task_id, worker_id: "test-workload-credential"
        self.health = AgentHealthStore(str(root / "health.sqlite"))
        self.adapter = FakeProcessAdapter()

    def test_composition_shares_activation_registry_and_health_store(self):
        deployment = build_specialist_worker_deployment(
            runtime=self.runtime, worker_id="research-worker",
            service_actor_id="worker", handlers={"research": lambda value: value},
            activation_registry=self.registry, agent_health_store=self.health,
            process_adapter=self.adapter,
            workload_credential_provider=self.credential_provider,
        )
        self.assertIs(deployment.worker.activation_registry, self.registry)
        self.assertIs(deployment.supervisor.agent_health_store, self.health)
        self.assertIs(deployment.supervisor.worker, deployment.worker)
        self.assertIs(deployment.worker.workload_credential_provider, self.credential_provider)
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
            workload_credential_provider=self.credential_provider,
        )
        self.assertEqual(deployment.start()["status"], "running")
        self.assertEqual(len(self.adapter.started), 1)
        self.assertEqual(deployment.stop()["status"], "stopped")

    def test_production_deployment_rejects_non_callable_credential_provider(self):
        with self.assertRaisesRegex(TypeError, "workload_credential_provider_invalid"):
            build_specialist_worker_deployment(
                runtime=self.runtime, worker_id="research-worker",
                service_actor_id="worker", handlers={"research": lambda value: value},
                activation_registry=self.registry, agent_health_store=self.health,
                process_adapter=self.adapter, workload_credential_provider="static-token",
            )
        self.assertEqual(self.adapter.started, [])

    def test_production_deployment_rejects_legacy_worker_id_only_runtime(self):
        insecure = TaskRuntime(
            WorkflowRunStore(str(Path(self.tmp.name) / "insecure.sqlite")),
            authorize=lambda *_args: True,
        )
        with self.assertRaisesRegex(ValueError, "production_worker_requires_central_authorization"):
            build_specialist_worker_deployment(
                runtime=insecure, worker_id="research-worker",
                service_actor_id="worker", handlers={"research": lambda value: value},
                activation_registry=self.registry, agent_health_store=self.health,
                process_adapter=self.adapter,
                workload_credential_provider=self.credential_provider,
            )
        self.assertEqual(self.adapter.started, [])

    def test_production_deployment_requires_delegated_workload_identity(self):
        database = str(Path(self.tmp.name) / "missing-identity.sqlite")
        gateway = AuthorizationGateway(AllowPolicy(), audit=lambda *_args: None)
        incomplete = TaskRuntime(
            WorkflowRunStore(database), authorization_gateway=gateway,
            principal_for_actor=lambda actor: Principal(
                actor, "service", tenant_id="tenant-1", agent_id="specialist-worker",
            ),
            policy_revision="policy-v1",
        )
        with self.assertRaisesRegex(
            ValueError, "production_worker_requires_authenticated_delegated_workload_identity",
        ):
            build_specialist_worker_deployment(
                runtime=incomplete, worker_id="research-worker",
                service_actor_id="worker", handlers={"research": lambda value: value},
                activation_registry=self.registry, agent_health_store=self.health,
                process_adapter=self.adapter,
                workload_credential_provider=self.credential_provider,
            )
        self.assertEqual(self.adapter.started, [])

    def test_composition_rejects_non_callable_host_handlers(self):
        with self.assertRaisesRegex(ValueError, "handlers_invalid"):
            build_specialist_worker_deployment(
                runtime=self.runtime, worker_id="research-worker",
                service_actor_id="worker", handlers={"research": "not-callable"},
                activation_registry=self.registry, agent_health_store=self.health,
                process_adapter=self.adapter,
                workload_credential_provider=self.credential_provider,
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
                workload_credential_provider=self.credential_provider,
            )
        self.assertEqual(self.adapter.started, [])


    def _build_deployment(self, worker_id, adapter=None):
        return build_specialist_worker_deployment(
            runtime=self.runtime, worker_id=worker_id,
            service_actor_id="worker", handlers={"research": lambda value: value},
            activation_registry=self.registry, agent_health_store=self.health,
            process_adapter=adapter or self.adapter,
            workload_credential_provider=self.credential_provider,
        )

    def test_fleet_starts_in_declared_order_and_stops_in_reverse(self):
        fleet = SpecialistWorkerFleet((
            self._build_deployment("research-a"),
            self._build_deployment("research-b"),
        ))
        started = fleet.start_all()
        self.assertEqual([item["status"] for item in started], ["running", "running"])
        self.assertEqual([item[1] for item in self.adapter.started], ["research-a", "research-b"])
        stopped = fleet.stop_all()
        self.assertEqual([item["worker_id"] for item in stopped], ["research-b", "research-a"])
        self.assertTrue(all(item["status"] == "stopped" for item in stopped))

    def test_fleet_cannot_stop_deployment_owned_by_another_fleet(self):
        deployment = self._build_deployment("research-shared")
        owner = SpecialistWorkerFleet((deployment,))
        observer = SpecialistWorkerFleet((deployment,))

        self.assertEqual(owner.start_all()[0]["status"], "running")
        refused = observer.stop_all()
        self.assertEqual(refused[0]["status"], "not_owned")
        self.assertEqual(deployment.health()["status"], "running")

        stopped = owner.stop_all()
        self.assertEqual(stopped[0]["status"], "stopped")
        self.assertEqual(deployment.health()["status"], "not_managed")

    def test_concurrent_fleet_start_does_not_roll_back_first_start(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingAdapter(FakeProcessAdapter):
            def start(self, target, *, stop_event, worker_id):
                entered.set()
                if not release.wait(timeout=5):
                    raise RuntimeError("test_start_barrier_timeout")
                return super().start(target, stop_event=stop_event, worker_id=worker_id)

        adapter = BlockingAdapter()
        fleet = SpecialistWorkerFleet((self._build_deployment("research-a", adapter),))
        outcomes = []

        def start_fleet():
            try:
                outcomes.append(("started", fleet.start_all()))
            except Exception as exc:
                outcomes.append(("rejected", exc))

        first = threading.Thread(target=start_fleet)
        second = threading.Thread(target=start_fleet)
        first.start()
        self.assertTrue(entered.wait(timeout=5))
        second.start()
        release.set()
        first.join(timeout=5)
        second.join(timeout=5)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual([kind for kind, _ in outcomes].count("started"), 1)
        self.assertEqual([kind for kind, _ in outcomes].count("rejected"), 1)
        self.assertEqual(fleet.health()[0]["status"], "running")
        self.assertEqual(fleet.stop_all()[0]["status"], "stopped")

    def test_duplicate_start_from_another_fleet_does_not_stop_live_worker(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingAdapter(FakeProcessAdapter):
            def start(self, target, *, stop_event, worker_id):
                entered.set()
                if not release.wait(timeout=5):
                    raise RuntimeError("test_start_barrier_timeout")
                return super().start(target, stop_event=stop_event, worker_id=worker_id)

        adapter = BlockingAdapter()
        deployment = self._build_deployment("research-shared", adapter)
        first_fleet = SpecialistWorkerFleet((deployment,))
        second_fleet = SpecialistWorkerFleet((deployment,))
        outcomes = []

        def start_first():
            try:
                outcomes.append(("first", first_fleet.start_all()))
            except Exception as exc:
                outcomes.append(("first_error", exc))

        def start_second():
            try:
                outcomes.append(("second", second_fleet.start_all()))
            except Exception as exc:
                outcomes.append(("second_error", exc))

        first = threading.Thread(target=start_first)
        second = threading.Thread(target=start_second)
        first.start()
        self.assertTrue(entered.wait(timeout=5))
        second.start()
        release.set()
        first.join(timeout=5)
        second.join(timeout=5)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual([kind for kind, _ in outcomes].count("first"), 1)
        self.assertEqual([kind for kind, _ in outcomes].count("second_error"), 1)
        self.assertEqual(deployment.health()["status"], "running")
        self.assertEqual(deployment.stop()["status"], "stopped")

    def test_fleet_start_failure_rolls_back_prior_workers_cooperatively(self):
        class FailingAdapter(FakeProcessAdapter):
            def start(self, target, *, stop_event, worker_id):
                if worker_id == "research-b":
                    raise RuntimeError("simulated_start_failure")
                return super().start(target, stop_event=stop_event, worker_id=worker_id)

        adapter = FailingAdapter()
        fleet = SpecialistWorkerFleet((
            self._build_deployment("research-a", adapter),
            self._build_deployment("research-b", adapter),
        ))
        with self.assertRaises(WorkerFleetStartupError) as raised:
            fleet.start_all()
        error = raised.exception
        self.assertEqual(error.failed_worker_id, "research-b")
        self.assertEqual(error.started_worker_ids, ("research-a",))
        self.assertEqual(error.stopped_worker_ids, ("research-a",))
        self.assertEqual(error.unresolved_worker_ids, ())
        self.assertEqual(fleet.health()[0]["status"], "not_managed")

    def test_rollback_stop_exception_retains_ownership_for_retry(self):
        class FailingSecondStartAdapter(FakeProcessAdapter):
            def start(self, target, *, stop_event, worker_id):
                if worker_id == "research-b":
                    raise RuntimeError("simulated_start_failure")
                return super().start(
                    target, stop_event=stop_event, worker_id=worker_id,
                )

        adapter = FailingSecondStartAdapter()
        first = self._build_deployment("research-a", adapter)
        second = self._build_deployment("research-b", adapter)
        original_stop = first.stop
        attempts = {"count": 0}

        def fail_once():
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("simulated_cooperative_stop_failure")
            return original_stop()

        object.__setattr__(first, "stop", fail_once)
        fleet = SpecialistWorkerFleet((first, second))
        with self.assertRaises(WorkerFleetStartupError) as raised:
            fleet.start_all()
        self.assertEqual(raised.exception.unresolved_worker_ids, ("research-a",))
        self.assertEqual(fleet.health()[0]["status"], "running")
        retried = fleet.stop_all()
        self.assertEqual(
            next(item for item in retried if item["worker_id"] == "research-a")["status"],
            "stopped",
        )
        self.assertEqual(fleet.health()[0]["status"], "not_managed")

    def test_incomplete_startup_rollback_retains_ownership_for_retry(self):
        class DelayedStopEvent(FakeStopEvent):
            def __init__(self):
                super().__init__()
                self.calls = 0

            def set(self):
                self.calls += 1
                if self.calls >= 2:
                    self.stopped = True

        class DelayedStopAdapter(FakeProcessAdapter):
            def create_stop_event(self):
                return DelayedStopEvent()

            def start(self, target, *, stop_event, worker_id):
                if worker_id == "research-b":
                    raise RuntimeError("simulated_start_failure")
                return super().start(target, stop_event=stop_event, worker_id=worker_id)

        adapter = DelayedStopAdapter()
        fleet = SpecialistWorkerFleet((
            self._build_deployment("research-a", adapter),
            self._build_deployment("research-b", adapter),
        ))
        with self.assertRaises(WorkerFleetStartupError) as raised:
            fleet.start_all()
        self.assertEqual(raised.exception.unresolved_worker_ids, ("research-a",))
        self.assertEqual(fleet.health()[0]["status"], "running")

        retried = fleet.stop_all()
        retried_worker = next(
            item for item in retried if item["worker_id"] == "research-a"
        )
        self.assertEqual(retried_worker["status"], "stopped")
        self.assertEqual(fleet.health()[0]["status"], "not_managed")

    def test_fleet_preflight_rejects_revoked_specialist_before_any_start(self):
        fleet = SpecialistWorkerFleet((
            self._build_deployment("research-a"),
            self._build_deployment("research-b"),
        ))
        self.registry.deactivate(
            actor_id="admin", agent_id="research", expected_version="1.0.0",
            expected_digest=self.catalog.get(agent_id="research", version="1.0.0")["digest"],
        )
        with self.assertRaisesRegex(ValueError, "worker_agent_not_activatable"):
            fleet.start_all()
        self.assertEqual(self.adapter.started, [])

    def test_fleet_rejects_worker_object_mismatch_even_when_ids_match(self):
        deployment = self._build_deployment("research-a")
        other = self._build_deployment("research-a")
        mismatched = replace(deployment, worker=other.worker)
        fleet = SpecialistWorkerFleet((mismatched,))
        with self.assertRaisesRegex(ValueError, "worker_fleet_identity_mismatch"):
            fleet.validate()
        self.assertEqual(self.adapter.started, [])

    def test_fleet_rejects_duplicate_worker_ids(self):
        with self.assertRaisesRegex(ValueError, "worker_fleet_duplicate_id"):
            SpecialistWorkerFleet((
                self._build_deployment("research-a"),
                self._build_deployment("research-a"),
            ))


    def test_fleet_repeated_stop_is_idempotent_and_does_not_claim_external_worker(self):
        deployment = self._build_deployment("research-repeat")
        fleet = SpecialistWorkerFleet((deployment,))

        self.assertEqual(fleet.start_all()[0]["status"], "running")
        self.assertEqual(fleet.stop_all()[0]["status"], "stopped")
        self.assertEqual(fleet.stop_all()[0]["status"], "not_owned")
        self.assertEqual(deployment.health()["status"], "not_managed")


if __name__ == "__main__":
    unittest.main()
