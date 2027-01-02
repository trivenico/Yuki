import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from automation.agent_activation import (
    AgentActivationConflict, AgentActivationRegistry, TrustedHandlerBinding,
)
from automation.agent_catalog import AgentManifestStore


class AgentActivationRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite3"))
        self.handler = lambda request: "handled:" + request
        self.registry = AgentActivationRegistry(
            str(root / "activation.sqlite3"), self.catalog,
            {"research": TrustedHandlerBinding(
                self.handler, frozenset({"research", "summarize"}),
                frozenset({"web:read"}),
            )},
        )
        self.now = datetime(2026, 12, 7, tzinfo=timezone.utc)

    def publish(self, version, *, capabilities=None, permissions=None):
        manifest = {
            "agent_id": "research", "name": "Research", "version": version,
            "capabilities": capabilities or ["research"],
            "action": "emit", "permissions": permissions or [],
        }
        submitted = self.catalog.submit(owner_id="owner", manifest=manifest, now=self.now)
        return self.catalog.review(
            reviewer_id="admin", agent_id="research", version=version,
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )

    def test_pending_manifest_cannot_be_activated(self):
        manifest = {
            "agent_id": "research", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        }
        pending = self.catalog.submit(owner_id="owner", manifest=manifest, now=self.now)
        with self.assertRaises(AgentActivationConflict):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.0.0",
                expected_digest=pending["digest"], expected_active_version=None, now=self.now,
            )
        self.assertIsNone(self.registry.get_active(agent_id="research"))

    def test_activation_requires_host_handler_and_authority_ceiling(self):
        approved = self.publish("1.0.0", capabilities=["research", "admin"])
        with self.assertRaises(AgentActivationConflict):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.0.0",
                expected_digest=approved["digest"], expected_active_version=None, now=self.now,
            )
        no_handler = AgentActivationRegistry(
            str(Path(self.tmp.name) / "empty.sqlite3"), self.catalog, {},
        )
        approved2 = self.publish("1.1.0", capabilities=["research"])
        with self.assertRaises(AgentActivationConflict):
            no_handler.activate(
                actor_id="admin", agent_id="research", version="1.1.0",
                expected_digest=approved2["digest"], expected_active_version=None, now=self.now,
            )

        permission_escalation = self.publish("1.2.0", permissions=["secrets:read"])
        with self.assertRaises(AgentActivationConflict):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.2.0",
                expected_digest=permission_escalation["digest"], now=self.now, expected_active_version=None
            )
        with self.assertRaises(AgentActivationConflict):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.2.0",
                expected_digest="0" * 64, now=self.now, expected_active_version=None
            )

    def test_activation_pins_approved_version_and_resolves_host_handler(self):
        first = self.publish("1.0.0")
        result = self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=first["digest"], expected_active_version=None, now=self.now,
        )
        self.assertEqual(result["state"], "active")
        self.assertEqual(self.registry.resolve(agent_id="research").handler("query"), "handled:query")
        second = self.publish("1.1.0")
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.1.0",
            expected_digest=second["digest"], expected_active_version="1.0.0", now=self.now,
        )
        self.assertEqual(self.registry.get_active(agent_id="research")["version"], "1.1.0")

    def test_resolved_authority_is_narrowed_to_manifest_grants(self):
        approved = self.publish(
            "1.0.0", capabilities=["research"], permissions=["web:read"],
        )
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=approved["digest"], expected_active_version=None,
            now=self.now,
        )
        resolved = self.registry.resolve(agent_id="research")
        self.assertIsNotNone(resolved)
        self.assertIs(resolved.handler, self.handler)
        self.assertEqual(resolved.capabilities, frozenset({"research"}))
        self.assertEqual(resolved.permissions, frozenset({"web:read"}))
        self.assertNotIn("summarize", resolved.capabilities)
        self.assertNotIn("admin", resolved.capabilities)
        self.assertNotIn("secrets:read", resolved.permissions)

    def test_activation_is_compare_and_set_and_rejects_stale_operator_state(self):
        first = self.publish("1.0.0")
        second = self.publish("1.1.0")
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=first["digest"], expected_active_version=None, now=self.now,
        )
        with self.assertRaises(AgentActivationConflict):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.1.0",
                expected_digest=second["digest"], expected_active_version=None, now=self.now,
            )
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.1.0",
            expected_digest=second["digest"], expected_active_version="1.0.0", now=self.now,
        )
        self.assertEqual(self.registry.get_active(agent_id="research")["version"], "1.1.0")

    def test_rollback_is_compare_and_set_and_audited(self):
        first = self.publish("1.0.0")
        second = self.publish("1.1.0")
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=first["digest"], now=self.now, expected_active_version=None
        )
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.1.0",
            expected_digest=second["digest"], expected_active_version="1.0.0", now=self.now,
        )
        with self.assertRaises(AgentActivationConflict):
            self.registry.rollback(
                actor_id="admin", agent_id="research", target_version="1.0.0",
                expected_digest=first["digest"], expected_active_version="9.9.9",
                now=self.now,
            )
        rolled = self.registry.rollback(
            actor_id="admin", agent_id="research", target_version="1.0.0",
            expected_digest=first["digest"], expected_active_version="1.1.0",
            now=self.now,
        )
        self.assertEqual(rolled["version"], "1.0.0")
        self.assertEqual(
            [event["action"] for event in self.registry.audit(agent_id="research")],
            ["activated", "activated", "rolled_back"],
        )

    def test_audit_limit_returns_most_recent_events_in_chronological_order(self):
        records = [self.publish(version) for version in ("1.0.0", "1.1.0", "1.2.0")]
        expected_active_version = None
        for record, version in zip(records, ("1.0.0", "1.1.0", "1.2.0")):
            self.registry.activate(
                actor_id="admin", agent_id="research", version=version,
                expected_digest=record["digest"],
                expected_active_version=expected_active_version, now=self.now,
            )
            expected_active_version = version

        events = self.registry.audit(agent_id="research", limit=2)

        self.assertEqual([event["version"] for event in events], ["1.1.0", "1.2.0"])
        self.assertEqual([event["action"] for event in events], ["activated", "activated"])

    def test_revoked_pin_fails_closed_and_deactivation_is_guarded(self):
        approved = self.publish("1.0.0")
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=approved["digest"], now=self.now, expected_active_version=None
        )
        self.catalog.revoke(
            reviewer_id="admin", agent_id="research", version="1.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        self.assertIsNone(self.registry.resolve(agent_id="research"))
        self.assertIsNone(self.registry.get_active(agent_id="research"))
        self.assertEqual(self.registry.list_active(), ())
        with self.assertRaises(AgentActivationConflict):
            self.registry.deactivate(
                actor_id="admin", agent_id="research", expected_version="1.0.0",
                expected_digest="0" * 64, now=self.now,
            )
        result = self.registry.deactivate(
            actor_id="admin", agent_id="research", expected_version="1.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        self.assertEqual(result["state"], "inactive")
        self.assertIsNone(self.registry.get_active(agent_id="research"))


    def test_lifecycle_rejects_naive_timestamps_without_mutating_state(self):
        first = self.publish("1.0.0")
        second = self.publish("1.1.0")
        third = self.publish("1.2.0")
        naive = datetime(2026, 12, 7, 12, 0, 0)

        with self.assertRaisesRegex(
            ValueError, "activation_timestamp_must_be_timezone_aware"
        ):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.2.0",
                expected_digest=third["digest"], expected_active_version=None,
                now=naive,
            )

        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=first["digest"], expected_active_version=None,
            now=self.now,
        )
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.1.0",
            expected_digest=second["digest"], expected_active_version="1.0.0",
            now=self.now,
        )

        with self.assertRaisesRegex(
            ValueError, "activation_timestamp_must_be_timezone_aware"
        ):
            self.registry.rollback(
                actor_id="admin", agent_id="research", target_version="1.0.0",
                expected_digest=first["digest"], expected_active_version="1.1.0",
                now=naive,
            )
        with self.assertRaisesRegex(
            ValueError, "activation_timestamp_must_be_timezone_aware"
        ):
            self.registry.deactivate(
                actor_id="admin", agent_id="research", expected_version="1.1.0",
                expected_digest=second["digest"], now=naive,
            )

        self.assertEqual(self.registry.get_active(agent_id="research")["version"], "1.1.0")
        self.assertEqual(
            [event["action"] for event in self.registry.audit(agent_id="research")],
            ["activated", "activated"],
        )


if __name__ == "__main__":
    unittest.main()
