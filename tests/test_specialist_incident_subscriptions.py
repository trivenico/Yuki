import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from core.specialist_incident_subscriptions import SpecialistIncidentSubscriptionStore


class SpecialistIncidentSubscriptionStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SpecialistIncidentSubscriptionStore(
            Path(self.tmp.name) / "subscriptions.sqlite3"
        )
        self.now = datetime(2026, 12, 7, 10, tzinfo=timezone.utc)

    def test_subscriptions_are_explicit_and_owner_scoped(self):
        self.assertEqual(self.store.list_subscriptions(owner_id="owner-a"), [])
        self.assertEqual(self.store.subscribers_for_agent(agent_id="agent-a"), ())
        self.store.set_subscription(
            owner_id="owner-a", agent_id="agent-a", enabled=True, now=self.now,
        )
        self.store.set_subscription(
            owner_id="owner-b", agent_id="agent-a", enabled=False, now=self.now,
        )
        self.assertEqual(self.store.subscribers_for_agent(agent_id="agent-a"), ("owner-a",))
        self.assertEqual(len(self.store.list_subscriptions(owner_id="owner-a")), 1)
        self.assertEqual(len(self.store.list_subscriptions(owner_id="owner-b")), 1)

    def test_disable_is_immediate_and_persistent(self):
        self.store.set_subscription(
            owner_id="owner-a", agent_id="agent-a", enabled=True, now=self.now,
        )
        self.store.set_subscription(
            owner_id="owner-a", agent_id="agent-a", enabled=False, now=self.now,
        )
        reopened = SpecialistIncidentSubscriptionStore(self.store.path)
        self.assertEqual(reopened.subscribers_for_agent(agent_id="agent-a"), ())
        self.assertFalse(reopened.list_subscriptions(owner_id="owner-a")[0]["enabled"])

    def test_validation_rejects_invalid_identity_and_truthy_boolean(self):
        with self.assertRaises(ValueError):
            self.store.set_subscription(
                owner_id="owner-a", agent_id="agent-a", enabled=1,
            )
        with self.assertRaises(ValueError):
            self.store.set_subscription(
                owner_id="owner-a", agent_id="../agent", enabled=True,
            )
        with self.assertRaises(ValueError):
            self.store.list_subscriptions(owner_id=" ")

    def test_authorized_subscribers_recheck_current_visibility(self):
        self.store.set_subscription(
            owner_id="owner-a", agent_id="agent-a", enabled=True, now=self.now,
        )
        self.store.set_subscription(
            owner_id="owner-b", agent_id="agent-a", enabled=True, now=self.now,
        )
        self.assertEqual(
            self.store.authorized_subscribers_for_agent(
                agent_id="agent-a",
                authorization_check=lambda *, owner_id, agent_id: owner_id == "owner-a",
            ),
            ("owner-a",),
        )
        with self.assertRaises(RuntimeError):
            self.store.authorized_subscribers_for_agent(
                agent_id="agent-a",
                authorization_check=lambda **_: (_ for _ in ()).throw(RuntimeError("catalog unavailable")),
            )

    def test_requires_timezone_aware_timestamp(self):
        with self.assertRaises(ValueError):
            self.store.set_subscription(
                owner_id="owner-a", agent_id="agent-a", enabled=True,
                now=datetime(2026, 12, 7, 10),
            )


if __name__ == "__main__":
    unittest.main()
