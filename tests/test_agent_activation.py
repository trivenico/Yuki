import sqlite3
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
                frozenset({"web:read", "workspace:read"}),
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

    def test_exact_activation_pin_detects_deactivation_and_replacement(self):
        first = self.publish("1.0.0")
        active = self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=first["digest"], now=self.now,
        )
        pin = {
            "agent_id": "research", "version": active["version"],
            "digest": active["digest"], "activated_at": active["activated_at"],
            "activation_id": active["activation_id"],
        }
        self.assertTrue(self.registry.is_active_pin(**pin))
        self.registry.deactivate(
            actor_id="admin", agent_id="research",
            expected_version="1.0.0", expected_digest=first["digest"], now=self.now,
        )
        self.assertFalse(self.registry.is_active_pin(**pin))
        second = self.publish("1.1.0")
        replacement = self.registry.activate(
            actor_id="admin", agent_id="research", version="1.1.0",
            expected_digest=second["digest"], now=self.now,
        )
        self.assertFalse(self.registry.is_active_pin(**pin))
        self.assertTrue(self.registry.is_active_pin(
            agent_id="research", version=replacement["version"],
            digest=replacement["digest"], activated_at=replacement["activated_at"],
            activation_id=replacement["activation_id"],
        ))


    def test_reactivation_with_same_version_and_timestamp_gets_new_generation(self):
        approved = self.publish("1.0.0")
        first = self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        old_pin = {
            "agent_id": "research", "version": first["version"],
            "digest": first["digest"], "activated_at": first["activated_at"],
            "activation_id": first["activation_id"],
        }
        self.registry.deactivate(
            actor_id="admin", agent_id="research", expected_version="1.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        second = self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        self.assertEqual(first["activated_at"], second["activated_at"])
        self.assertNotEqual(first["activation_id"], second["activation_id"])
        self.assertFalse(self.registry.is_active_pin(**old_pin))
        self.assertTrue(self.registry.is_active_pin(
            agent_id="research", version=second["version"], digest=second["digest"],
            activated_at=second["activated_at"], activation_id=second["activation_id"],
        ))


    def test_legacy_active_pin_schema_is_backfilled_with_generation(self):
        approved = self.publish("1.0.0")
        legacy_path = Path(self.tmp.name) / "legacy-activation.sqlite3"
        db = sqlite3.connect(legacy_path)
        try:
            db.execute("""
                CREATE TABLE agent_active_versions (
                    agent_id TEXT PRIMARY KEY,
                    version TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    activated_by TEXT NOT NULL,
                    activated_at TEXT NOT NULL
                )
            """)
            db.execute(
                "INSERT INTO agent_active_versions VALUES (?, ?, ?, ?, ?)",
                ("research", "1.0.0", approved["digest"], "admin", self.now.isoformat()),
            )
            db.commit()
        finally:
            db.close()
        migrated = AgentActivationRegistry(
            str(legacy_path), self.catalog,
            {"research": TrustedHandlerBinding(
                self.handler, frozenset({"research"}), frozenset(),
            )},
        )
        active = migrated.get_active(agent_id="research")
        self.assertIsNotNone(active)
        self.assertRegex(active["activation_id"], r"^[a-f0-9]{32}$")
        self.assertTrue(migrated.is_active_pin(
            agent_id="research", version="1.0.0", digest=approved["digest"],
            activated_at=self.now.isoformat(), activation_id=active["activation_id"],
        ))

    def test_pending_manifest_cannot_be_activated(self):
        manifest = {
            "agent_id": "research", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        }
        pending = self.catalog.submit(owner_id="owner", manifest=manifest, now=self.now)
        with self.assertRaises(AgentActivationConflict):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.0.0",
                expected_digest=pending["digest"], now=self.now,
            )
        self.assertIsNone(self.registry.get_active(agent_id="research"))

    def test_activation_requires_host_handler_and_authority_ceiling(self):
        approved = self.publish("1.0.0", capabilities=["research", "admin"])
        with self.assertRaises(AgentActivationConflict):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.0.0",
                expected_digest=approved["digest"], now=self.now,
            )
        no_handler = AgentActivationRegistry(
            str(Path(self.tmp.name) / "empty.sqlite3"), self.catalog, {},
        )
        approved2 = self.publish("1.1.0", capabilities=["research"])
        with self.assertRaises(AgentActivationConflict):
            no_handler.activate(
                actor_id="admin", agent_id="research", version="1.1.0",
                expected_digest=approved2["digest"], now=self.now,
            )

        permission_escalation = self.publish("1.2.0", permissions=["secrets:read"])
        with self.assertRaises(AgentActivationConflict):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.2.0",
                expected_digest=permission_escalation["digest"], now=self.now,
            )
        with self.assertRaises(AgentActivationConflict):
            self.registry.activate(
                actor_id="admin", agent_id="research", version="1.2.0",
                expected_digest="0" * 64, now=self.now,
            )

    def test_activation_pins_approved_version_and_resolves_host_handler(self):
        first = self.publish("1.0.0")
        result = self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=first["digest"], now=self.now,
        )
        self.assertEqual(result["state"], "active")
        self.assertEqual(self.registry.resolve(agent_id="research").handler("query"), "handled:query")
        second = self.publish("1.1.0")
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.1.0",
            expected_digest=second["digest"], now=self.now,
        )
        self.assertEqual(self.registry.get_active(agent_id="research")["version"], "1.1.0")

    def test_resolve_rechecks_activation_after_catalog_validation(self):
        approved = self.publish("3.0.0")
        self.registry.activate(
            actor_id="admin", agent_id="research", version="3.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        original = self.registry._approved_binding

        def deactivate_during_catalog_validation(agent_id, version, digest):
            result = original(agent_id, version, digest)
            self.registry.deactivate(
                actor_id="admin", agent_id=agent_id, expected_version=version,
                expected_digest=digest, now=self.now,
            )
            return result

        self.registry._approved_binding = deactivate_during_catalog_validation
        self.assertIsNone(self.registry.resolve(agent_id="research"))

    def test_get_active_rechecks_activation_after_catalog_validation(self):
        approved = self.publish("3.1.0")
        self.registry.activate(
            actor_id="admin", agent_id="research", version="3.1.0",
            expected_digest=approved["digest"], now=self.now,
        )
        original = self.registry._approved_binding

        def deactivate_during_catalog_validation(agent_id, version, digest):
            result = original(agent_id, version, digest)
            self.registry.deactivate(
                actor_id="admin", agent_id=agent_id, expected_version=version,
                expected_digest=digest, now=self.now,
            )
            return result

        self.registry._approved_binding = deactivate_during_catalog_validation
        self.assertIsNone(self.registry.get_active(agent_id="research"))

    def test_resolved_binding_is_narrowed_to_manifest_grants(self):
        approved = self.publish(
            "2.0.0", capabilities=["research"], permissions=["web:read"],
        )
        self.registry.activate(
            actor_id="admin", agent_id="research", version="2.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        resolved = self.registry.resolve(agent_id="research")
        self.assertIsNotNone(resolved)
        self.assertIs(resolved.handler, self.handler)
        self.assertEqual(resolved.capabilities, frozenset({"research"}))
        self.assertEqual(resolved.permissions, frozenset({"web:read"}))
        self.assertNotIn("summarize", resolved.capabilities)
        self.assertNotIn("workspace:read", resolved.permissions)

    def test_rollback_is_compare_and_set_and_audited(self):
        first = self.publish("1.0.0")
        second = self.publish("1.1.0")
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=first["digest"], now=self.now,
        )
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.1.0",
            expected_digest=second["digest"], now=self.now,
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

    def test_revoked_pin_fails_closed_and_deactivation_is_guarded(self):
        approved = self.publish("1.0.0")
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        self.catalog.revoke(
            reviewer_id="admin", agent_id="research", version="1.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        self.assertIsNone(self.registry.resolve(agent_id="research"))
        self.assertIsNone(self.registry.get_active(agent_id="research"))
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


if __name__ == "__main__":
    unittest.main()
