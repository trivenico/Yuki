import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_deployment import AgentDeploymentConflict, AgentDeploymentSupervisor
from automation.agent_health import AgentHealthStore


class AgentDeploymentSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite"))
        self.activation = AgentActivationRegistry(
            str(root / "activation.sqlite"), self.catalog,
            {"research": TrustedHandlerBinding(
                lambda value: value, frozenset({"research"}), frozenset(),
            )},
        )
        self.health = AgentHealthStore(str(root / "health.sqlite"))
        self.supervisor = AgentDeploymentSupervisor(
            str(root / "deployment.sqlite"), self.activation, self.health,
        )
        now = datetime(2026, 12, 7, tzinfo=timezone.utc)
        submitted = self.catalog.submit(owner_id="owner", manifest={
            "agent_id": "research", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        }, now=now)
        self.approved = self.catalog.review(
            reviewer_id="admin", agent_id="research", version="1.0.0",
            expected_digest=submitted["digest"], approve=True, now=now,
        )

    def desired_active(self, expected_generation=0):
        return self.supervisor.set_desired(
            actor_id="operator", agent_id="research", desired_state="active",
            expected_generation=expected_generation, version="1.0.0",
            digest=self.approved["digest"],
        )

    def test_reconciliation_reports_activation_drift_without_activating(self):
        self.desired_active()
        state = self.supervisor.reconcile(agent_id="research")
        self.assertEqual(state["status"], "activation_drift")
        self.assertEqual(state["actions"], ["operator_activate_desired_version"])
        self.assertIsNone(self.activation.get_active(agent_id="research"))

    def test_reconciliation_reports_starting_then_ready_after_heartbeat(self):
        self.desired_active()
        self.activation.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=self.approved["digest"],
        )
        self.assertEqual(self.supervisor.reconcile(agent_id="research")["status"], "active_without_heartbeat")
        self.health.heartbeat(
            worker_id="worker-1", agent_ids=["research"], status="running",
        )
        state = self.supervisor.reconcile(agent_id="research")
        self.assertEqual(state["status"], "active_with_heartbeat")
        self.assertEqual(state["actions"], ["verify_worker_activation_enforcement"])

    def test_drift_and_degraded_health_are_distinguished(self):
        self.desired_active()
        self.activation.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=self.approved["digest"],
        )
        self.health.heartbeat(
            worker_id="worker-1", agent_ids=["research"], status="degraded",
            last_error_code="worker_cycle_failed",
        )
        self.assertEqual(self.supervisor.reconcile(agent_id="research")["status"], "active_with_degraded_heartbeat")
        self.catalog.revoke(
            reviewer_id="admin", agent_id="research", version="1.0.0",
            expected_digest=self.approved["digest"],
        )
        self.assertEqual(self.supervisor.reconcile(agent_id="research")["status"], "activation_invalid")

    def test_desired_stop_requires_operator_deactivation_and_cas(self):
        self.desired_active()
        self.activation.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=self.approved["digest"],
        )
        stopped = self.supervisor.set_desired(
            actor_id="operator", agent_id="research", desired_state="stopped",
            expected_generation=1,
        )
        self.assertEqual(stopped["generation"], 2)
        self.assertEqual(
            self.supervisor.reconcile(agent_id="research")["status"],
            "deactivation_required",
        )
        with self.assertRaises(AgentDeploymentConflict):
            self.supervisor.set_desired(
                actor_id="operator", agent_id="research", desired_state="active",
                expected_generation=1, version="1.0.0", digest=self.approved["digest"],
            )
        self.activation.deactivate(
            actor_id="admin", agent_id="research", expected_version="1.0.0",
            expected_digest=self.approved["digest"],
        )
        self.assertEqual(self.supervisor.reconcile(agent_id="research")["status"], "stopped")

    def test_desired_active_rejects_pending_or_revoked_manifest(self):
        pending = self.catalog.submit(owner_id="owner", manifest={
            "agent_id": "pending-agent", "name": "Pending", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        })
        with self.assertRaisesRegex(ValueError, "manifest_not_approved"):
            self.supervisor.set_desired(
                actor_id="operator", agent_id="pending-agent", desired_state="active",
                expected_generation=0, version="1.0.0", digest=pending["digest"],
            )
        with self.assertRaises(ValueError):
            self.supervisor.set_desired(
                actor_id="operator", agent_id="research", desired_state=["active"],
                expected_generation=0, version="1.0.0", digest=self.approved["digest"],
            )
        with self.assertRaises(ValueError):
            self.supervisor.set_desired(
                actor_id="operator", agent_id="research", desired_state="active",
                expected_generation=None, version="1.0.0", digest=self.approved["digest"],
            )

    def test_desired_generation_is_bounded_before_sqlite_overflow(self):
        with self.assertRaisesRegex(ValueError, "expected_generation_invalid"):
            self.controller.set_desired(
                actor_id="admin", agent_id="research", desired_state="stopped",
                expected_generation=(2**63) - 1, now=self.now,
            )

    def test_unmanaged_agent_and_bounded_audit(self):
        self.assertEqual(
            self.supervisor.reconcile(agent_id="unknown")["status"], "unmanaged",
        )
        self.desired_active()
        events = self.supervisor.audit(agent_id="research")
        self.assertEqual(events[0]["action"], "desired_active")
        self.assertEqual(events[0]["generation"], 1)


if __name__ == "__main__":
    unittest.main()
