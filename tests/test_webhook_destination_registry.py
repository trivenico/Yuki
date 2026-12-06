import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.webhook_destination_registry import (
    SQLiteWebhookDestinationRegistry,
    WebhookDestinationDenied,
    WebhookDestinationVerificationError,
)


class WebhookDestinationRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = "ws-" + "z" * 24
        self.owner = SimpleNamespace(user_id="owner")
        self.member = SimpleNamespace(user_id="member")
        self.allowed = True
        self.verify = True
        self.verifications = []
        self.registry = SQLiteWebhookDestinationRegistry(
            str(Path(self.temp.name) / "destinations.sqlite3"),
            authorize=lambda actor, action, workspace: (
                self.allowed and actor is self.owner
                and action in {"integrations:manage", "integrations:read", "workspace:audit:read"}
                and workspace == self.workspace
            ),
            verify_endpoint=lambda url, challenge, secret_ref: (
                self.verifications.append((url, challenge, secret_ref)) or self.verify
            ),
            allowed_hosts={"hooks.example.test"},
            clock=lambda: 1000,
        )

    def tearDown(self):
        self.temp.cleanup()

    def register(self):
        return self.registry.register(
            actor=self.owner, workspace_id=self.workspace,
            destination_id="ops-webhook",
            endpoint_url="https://hooks.example.test/yuki/alerts",
            secret_ref="secret-v1",
        )

    def test_register_requires_verification_and_persists_no_secret_value(self):
        record = self.register()
        self.assertEqual(record.status, "active")
        self.assertEqual(record.host, "hooks.example.test")
        self.assertFalse(hasattr(record, "secret_ref"))
        visible = self.registry.get_active(
            actor=self.owner, workspace_id=self.workspace, destination_id="ops-webhook",
        )
        self.assertFalse(hasattr(visible, "secret_ref"))
        self.assertEqual(self.verifications[0][2], "secret-v1")
        binding = self.registry.resolve_for_trusted_delivery(
            workspace_id=self.workspace, destination_id="ops-webhook",
        )
        self.assertEqual(binding, {
            "url": "https://hooks.example.test/yuki/alerts",
            "secret_id": "secret-v1",
        })
        # Registry returns only a secret reference; the secret value is never stored here.

    def test_rejects_unverified_and_unapproved_destinations(self):
        self.verify = False
        with self.assertRaises(WebhookDestinationVerificationError):
            self.register()
        self.verify = True
        with self.assertRaises(ValueError):
            self.registry.register(
                actor=self.owner, workspace_id=self.workspace,
                destination_id="evil", endpoint_url="http://hooks.example.test/path",
                secret_ref="secret-v1",
            )
        with self.assertRaises(ValueError):
            self.registry.register(
                actor=self.owner, workspace_id=self.workspace,
                destination_id="evil", endpoint_url="https://attacker.example/path",
                secret_ref="secret-v1",
            )

    def test_rotation_requires_new_secret_verification_and_is_version_guarded(self):
        self.register()
        self.verify = False
        with self.assertRaises(WebhookDestinationVerificationError):
            self.registry.rotate_secret(
                actor=self.owner, workspace_id=self.workspace,
                destination_id="ops-webhook", new_secret_ref="secret-v2",
            )
        self.verify = True
        rotated = self.registry.rotate_secret(
            actor=self.owner, workspace_id=self.workspace,
            destination_id="ops-webhook", new_secret_ref="secret-v2",
        )
        self.assertEqual(rotated.status, "active")
        self.assertEqual(
            self.registry.resolve_for_trusted_delivery(
                workspace_id=self.workspace, destination_id="ops-webhook",
            )["secret_id"],
            "secret-v2",
        )

    def test_disable_immediately_removes_delivery_binding(self):
        self.register()
        self.assertTrue(self.registry.disable(
            actor=self.owner, workspace_id=self.workspace, destination_id="ops-webhook",
        ))
        self.assertIsNone(self.registry.resolve_for_trusted_delivery(
            workspace_id=self.workspace, destination_id="ops-webhook",
        ))
        self.assertFalse(self.registry.disable(
            actor=self.owner, workspace_id=self.workspace, destination_id="ops-webhook",
        ))

    def test_authorization_is_fail_closed_and_audit_is_append_only(self):
        with self.assertRaises(WebhookDestinationDenied):
            self.registry.register(
                actor=self.member, workspace_id=self.workspace,
                destination_id="ops-webhook",
                endpoint_url="https://hooks.example.test/yuki/alerts",
                secret_ref="secret-v1",
            )
        self.register()
        events = self.registry.list_audit(actor=self.owner, workspace_id=self.workspace)
        self.assertEqual(events[0].action, "destination.verified")
        with self.registry._connect() as db:
            with self.assertRaises(Exception):
                db.execute("UPDATE webhook_destination_audit SET action='forged'")
            with self.assertRaises(Exception):
                db.execute("DELETE FROM webhook_destination_audit")

    def test_trusted_delivery_binding_is_workspace_scoped(self):
        self.register()
        self.assertIsNone(self.registry.resolve_for_trusted_delivery(
            workspace_id="ws-" + "x" * 24, destination_id="ops-webhook",
        ))


if __name__ == "__main__":
    unittest.main()
