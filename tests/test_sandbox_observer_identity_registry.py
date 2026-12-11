"""Observer identity registry regression tests; authored, not run."""
import tempfile
import unittest
from pathlib import Path

from core.sandbox_observer_identity_registry import SQLiteObserverIdentityRegistry


class SQLiteObserverIdentityRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = SQLiteObserverIdentityRegistry(
            Path(self.temp.name) / "observer-identities.db",
        )
        self.fingerprint = "a" * 64
        self.spiffe = "spiffe://yuki.example/yuki/observer/host-01"

    def provision(self):
        return self.registry.provision(
            certificate_sha256=self.fingerprint,
            spiffe_id=self.spiffe,
            owner_id="owner-1",
            attempt_id="attempt-1",
            signing_key_id="observer-key-1",
        )

    def test_certificate_maps_to_single_operator_authorized_attempt(self):
        record = self.provision()
        self.assertTrue(record.enabled)
        scope = self.registry.authorize(
            certificate_sha256=self.fingerprint, spiffe_id=self.spiffe,
        )
        self.assertEqual(scope.owner_id, "owner-1")
        self.assertEqual(scope.attempt_id, "attempt-1")
        self.assertEqual(scope.signing_key_id, "observer-key-1")

    def test_revocation_is_immediate_and_idempotent(self):
        self.provision()
        self.assertTrue(self.registry.revoke(certificate_sha256=self.fingerprint))
        self.assertFalse(self.registry.revoke(certificate_sha256=self.fingerprint))
        with self.assertRaisesRegex(PermissionError, "not_authorized"):
            self.registry.authorize(
                certificate_sha256=self.fingerprint, spiffe_id=self.spiffe,
            )

    def test_fingerprint_cannot_be_rebound_after_revocation(self):
        self.provision()
        self.registry.revoke(certificate_sha256=self.fingerprint)
        with self.assertRaisesRegex(ValueError, "fingerprint_conflict"):
            self.registry.provision(
                certificate_sha256=self.fingerprint,
                spiffe_id=self.spiffe, owner_id="other-owner",
                attempt_id="other-attempt", signing_key_id="other-key",
            )

    def test_wrong_spiffe_identity_fails_closed(self):
        self.provision()
        with self.assertRaisesRegex(PermissionError, "not_authorized"):
            self.registry.authorize(
                certificate_sha256=self.fingerprint,
                spiffe_id="spiffe://yuki.example/yuki/observer/other-host",
            )

    def test_reprovisioning_exact_active_mapping_is_idempotent(self):
        first = self.provision()
        second = self.provision()
        self.assertEqual(first.certificate_sha256, second.certificate_sha256)
        self.assertEqual(first.created_at, second.created_at)
