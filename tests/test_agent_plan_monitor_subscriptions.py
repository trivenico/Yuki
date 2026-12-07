import tempfile
import unittest
from pathlib import Path

from automation.agent_plan_monitor_subscriptions import AgentPlanMonitorSubscriptionStore


class AgentPlanMonitorSubscriptionStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.owner_grants = {"agent:lifecycle:subscribe", "agent:lifecycle:unsubscribe"}
        self.service_allowed = True
        self.store = AgentPlanMonitorSubscriptionStore(
            Path(self.temp.name) / "subscriptions.sqlite3",
            authorize_owner=lambda owner, action, plan: (
                owner == "owner-a" and action in self.owner_grants
            ),
            authorize_service=lambda actor, action: (
                actor == "monitor-service"
                and action == "agent:lifecycle:subscriptions:read"
                and self.service_allowed
            ),
        )

    def test_owner_opt_in_is_durable_and_service_read_is_separately_authorized(self):
        self.store.subscribe(owner_id="owner-a", plan_id="plan-1")
        restarted = AgentPlanMonitorSubscriptionStore(
            Path(self.temp.name) / "subscriptions.sqlite3",
            authorize_owner=lambda owner, action, plan: owner == "owner-a",
            authorize_service=lambda actor, action: actor == "monitor-service",
        )
        entries = restarted.list_for_monitor(service_actor_id="monitor-service")
        self.assertEqual([(item.owner_id, item.plan_id) for item in entries], [
            ("owner-a", "plan-1")
        ])

    def test_owner_cannot_subscribe_another_owner(self):
        with self.assertRaises(PermissionError):
            self.store.subscribe(owner_id="owner-b", plan_id="plan-1")
        with self.assertRaises(PermissionError):
            self.store.unsubscribe(owner_id="owner-b", plan_id="plan-1")

    def test_service_enumeration_fails_closed(self):
        self.service_allowed = False
        with self.assertRaises(PermissionError):
            self.store.list_for_monitor(service_actor_id="monitor-service")

    def test_unsubscribe_revokes_future_monitor_enumeration(self):
        self.store.subscribe(owner_id="owner-a", plan_id="plan-1")
        self.assertTrue(self.store.unsubscribe(owner_id="owner-a", plan_id="plan-1"))
        self.assertFalse(self.store.unsubscribe(owner_id="owner-a", plan_id="plan-1"))
        self.assertEqual(self.store.list_for_monitor(service_actor_id="monitor-service"), ())

    def test_registry_read_limit_is_enforced(self):
        self.store.subscribe(owner_id="owner-a", plan_id="plan-1")
        self.store.subscribe(owner_id="owner-a", plan_id="plan-2")
        with self.assertRaises(ValueError):
            self.store.list_for_monitor(service_actor_id="monitor-service", limit=1)

    def test_invalid_identifiers_and_limits_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.subscribe(owner_id=" ", plan_id="plan")
        with self.assertRaises(ValueError):
            self.store.subscribe(owner_id="owner-a", plan_id="x\x00y")
        with self.assertRaises(ValueError):
            self.store.list_for_monitor(service_actor_id="monitor-service", limit=0)


if __name__ == "__main__":
    unittest.main()
