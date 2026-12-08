import tempfile
import unittest
from pathlib import Path

from core.auth import BuiltInAuthService
from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_coordinator import SpecialistAgentCoordinator, SpecialistAgent
from automation.agent_health import AgentHealthStore
from automation.specialist_worker_deployment import SpecialistWorkerFleet
from automation.specialist_worker_host import (
    SpecialistWorkerSpec,
    compose_specialist_worker_host,
)
from automation.worker_service_principal import WorkerServicePrincipal
from automation.workflow_store import WorkflowRunStore


class FakeAdapter:
    def create_stop_event(self):
        raise AssertionError("composition must not create process events")

    def create_ready_event(self):
        raise AssertionError("composition must not create process events")

    def start(self, *_args, **_kwargs):
        raise AssertionError("composition must not start processes")


class SpecialistWorkerHostCompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"))
        self.auth.bootstrap_admin("owner-admin", "a-secure-test-password")
        self.workflow_store = WorkflowRunStore(str(root / "workflow.sqlite"))
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite"))
        self.registry = AgentActivationRegistry(
            str(root / "activation.sqlite"),
            self.catalog,
            {"research": TrustedHandlerBinding(
                lambda value: "result:" + value,
                frozenset({"research-analyst"}),
                frozenset(),
            )},
        )
        submitted = self.catalog.submit(owner_id="owner-admin", manifest={
            "agent_id": "research",
            "name": "Research",
            "version": "1.0.0",
            "capabilities": ["research-analyst"],
            "action": "emit",
            "permissions": [],
        })
        approved = self.catalog.review(
            reviewer_id="owner-admin",
            agent_id="research",
            version="1.0.0",
            expected_digest=submitted["digest"],
            approve=True,
        )
        self.registry.activate(
            actor_id="owner-admin",
            agent_id="research",
            version="1.0.0",
            expected_digest=approved["digest"],
        )
        self.health = AgentHealthStore(str(root / "health.sqlite"))
        self.principal = WorkerServicePrincipal("svc:yuki-workers")
        self.coordinator_factory = lambda runtime: SpecialistAgentCoordinator(
            runtime,
            str(root / "coordinator.sqlite"),
            [SpecialistAgent(
                agent_id="research", name="Research",
                capabilities=frozenset({"research-analyst"}), action="emit",
            )],
            authorize=lambda actor, action, _task: (
                actor == "owner-admin" and action == "agent:read"
            ),
        )
        self.spec = SpecialistWorkerSpec(
            worker_id="research-worker",
            agent_ids=("research",),
            process_adapter=FakeAdapter(),
        )

    def _compose(self, **overrides):
        values = {
            "workflow_store": self.workflow_store,
            "auth_service": self.auth,
            "service_principal": self.principal,
            "user_authorize": lambda actor, action, _task: (
                actor == "owner-admin" and action == "task:create"
            ),
            "activation_registry": self.registry,
            "agent_health_store": self.health,
            "worker_specs": (self.spec,),
            "coordinator_factory": self.coordinator_factory,
            "registry_actor_id": "owner-admin",
        }
        values.update(overrides)
        return compose_specialist_worker_host(**values)

    def test_composition_reuses_exact_workflow_store_and_authority(self):
        host = self._compose()
        self.assertIs(host.runtime.store, self.workflow_store)
        self.assertIs(host.service_principal, self.principal)
        self.assertIsInstance(host.coordinator, SpecialistAgentCoordinator)
        self.assertIs(host.coordinator.runtime, host.runtime)
        self.assertIsInstance(host.fleet, SpecialistWorkerFleet)
        deployment = host.fleet.deployments[0]
        self.assertIs(deployment.worker.runtime, host.runtime)
        self.assertIs(deployment.worker.activation_registry, self.registry)
        self.assertIs(deployment.supervisor.agent_health_store, self.health)
        self.assertEqual(host.health()[0]["status"], "not_managed")

    def test_construction_does_not_start_workers_or_create_process_events(self):
        host = self._compose()
        self.assertEqual(host.health()[0]["status"], "not_managed")
        self.assertEqual(host.stop()[0]["status"], "not_managed")

    def test_human_identity_collision_fails_before_host_is_returned(self):
        human = self.auth.list_users()[0]
        with self.assertRaisesRegex(ValueError, "conflicts_with_user"):
            self._compose(service_principal=WorkerServicePrincipal(human.user_id))

    def test_inactive_agent_fails_preflight(self):
        active = self.registry.get_active(agent_id="research")
        self.registry.deactivate(
            actor_id="owner-admin",
            agent_id="research",
            expected_version=active["version"],
            expected_digest=active["digest"],
        )
        with self.assertRaisesRegex(ValueError, "agent_not_activatable"):
            self._compose()

    def test_disabled_coordinator_agent_fails_preflight(self):
        disabled_factory = lambda runtime: SpecialistAgentCoordinator(
            runtime,
            str(Path(self.tmp.name) / "disabled-coordinator.sqlite"),
            [SpecialistAgent(
                agent_id="research", name="Research",
                capabilities=frozenset({"research-analyst"}), action="emit", enabled=False,
            )],
            authorize=lambda actor, action, _task: actor == "owner-admin" and action == "agent:read",
        )
        with self.assertRaisesRegex(ValueError, "worker_agent_not_registered_or_enabled"):
            self._compose(coordinator_factory=disabled_factory)

    def test_duplicate_worker_ids_fail_preflight(self):
        duplicate = SpecialistWorkerSpec(
            worker_id="research-worker",
            agent_ids=("research",),
            process_adapter=FakeAdapter(),
        )
        with self.assertRaisesRegex(ValueError, "worker_id_duplicate"):
            self._compose(worker_specs=(self.spec, duplicate))

    def test_empty_and_malformed_worker_specs_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "worker_specs_out_of_range"):
            self._compose(worker_specs=())
        with self.assertRaisesRegex(ValueError, "worker_agent_ids_invalid"):
            self._compose(worker_specs=(SpecialistWorkerSpec(
                worker_id="bad-worker", agent_ids=(), process_adapter=FakeAdapter(),
            ),))


if __name__ == "__main__":
    unittest.main()
