"""Security and lifecycle tests for paired-device capability grants."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.device_capability_grants import DeviceCapabilityGrantStore
from core.device_pairing import DevicePairingService


class DeviceCapabilityGrantStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "devices.sqlite3"
        self.pairing = DevicePairingService(self.database)
        self.store = DeviceCapabilityGrantStore(
            self.database, self.pairing,
            allowed_capabilities={"workspace.read", "workspace.write"},
        )
        self.owner = "owner-a"
        self.other = "owner-b"
        self.device = self._pair(self.owner, "Yuki Windows")
        self.other_device = self._pair(self.other, "Other PC")

    def tearDown(self):
        self.temp.cleanup()

    def _pair(self, owner, name):
        challenge = self.pairing.create_pairing_challenge(owner)
        return self.pairing.pair_device(challenge.code, name)

    def test_managed_connection_closes_after_commit_and_rollback(self):
        committed = self.store._connect()
        committed_raw = committed.connection
        with committed as db:
            db.execute("SELECT 1").fetchone()
        with self.assertRaises(sqlite3.ProgrammingError):
            committed_raw.execute("SELECT 1")

        rolled_back = self.store._connect()
        rolled_back_raw = rolled_back.connection
        with self.assertRaisesRegex(RuntimeError, "rollback_probe"):
            with rolled_back as db:
                db.execute("SELECT 1").fetchone()
                raise RuntimeError("rollback_probe")
        with self.assertRaises(sqlite3.ProgrammingError):
            rolled_back_raw.execute("SELECT 1")

    def test_grant_authorizes_only_exact_owner_device_and_capability(self):
        grant = self.store.grant(
            self.owner, self.device.device.device_id, "workspace.read",
            actor_id=self.owner, expires_in_seconds=600,
        )
        self.assertTrue(self.store.is_authorized(self.owner, self.device.device.device_id, "workspace.read"))
        self.assertFalse(self.store.is_authorized(self.other, self.device.device.device_id, "workspace.read"))
        self.assertFalse(self.store.is_authorized(self.owner, self.other_device.device.device_id, "workspace.read"))
        self.assertFalse(self.store.is_authorized(self.owner, self.device.device.device_id, "workspace.write"))
        self.assertEqual(grant["capability"], "workspace.read")

    def test_unreviewed_and_wildcard_capabilities_are_rejected(self):
        with self.assertRaisesRegex(PermissionError, "allowlist"):
            self.store.grant(
                self.owner, self.device.device.device_id, "filesystem.root",
                actor_id=self.owner, expires_in_seconds=600,
            )
        with self.assertRaises(ValueError):
            DeviceCapabilityGrantStore(
                self.database, self.pairing, allowed_capabilities={"*"},
            )

    def test_only_owner_can_grant_and_ttl_is_bounded(self):
        with self.assertRaisesRegex(PermissionError, "owner_approval"):
            self.store.grant(
                self.owner, self.device.device.device_id, "workspace.read",
                actor_id=self.other, expires_in_seconds=600,
            )
        for ttl in (59, 90 * 24 * 60 * 60 + 1, True):
            with self.assertRaises(ValueError):
                self.store.grant(
                    self.owner, self.device.device.device_id, "workspace.read",
                    actor_id=self.owner, expires_in_seconds=ttl,
                )

    def test_revoked_device_cannot_receive_or_use_grant(self):
        grant = self.store.grant(
            self.owner, self.device.device.device_id, "workspace.read",
            actor_id=self.owner, expires_in_seconds=600,
        )
        self.assertTrue(self.pairing.revoke_device(self.owner, self.device.device.device_id))
        self.assertFalse(self.store.is_authorized(self.owner, self.device.device.device_id, "workspace.read"))
        with self.assertRaisesRegex(PermissionError, "not_active"):
            self.store.grant(
                self.owner, self.device.device.device_id, "workspace.write",
                actor_id=self.owner, expires_in_seconds=600,
            )
        self.assertTrue(self.store.list_grants(self.owner)[0]["grant_id"] == grant["grant_id"])

    def test_expired_grant_is_not_authorized(self):
        grant = self.store.grant(
            self.owner, self.device.device.device_id, "workspace.read",
            actor_id=self.owner, expires_in_seconds=600,
        )
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE device_capability_grants SET expires_at='2000-01-01T00:00:00+00:00' WHERE grant_id=?",
                (grant["grant_id"],),
            )
        self.assertFalse(self.store.is_authorized(self.owner, self.device.device.device_id, "workspace.read"))

    def test_revocation_is_owner_scoped_and_audited(self):
        grant = self.store.grant(
            self.owner, self.device.device.device_id, "workspace.read",
            actor_id=self.owner, expires_in_seconds=600,
        )
        self.assertFalse(self.store.revoke(self.other, grant["grant_id"], actor_id=self.other))
        self.assertTrue(self.store.revoke(self.owner, grant["grant_id"], actor_id=self.owner))
        self.assertFalse(self.store.revoke(self.owner, grant["grant_id"], actor_id=self.owner))
        self.assertFalse(self.store.is_authorized(self.owner, self.device.device.device_id, "workspace.read"))
        events = self.store.audit_events(self.owner)
        self.assertEqual({event["event_type"] for event in events}, {"grant_created", "grant_revoked"})

    def test_audit_is_append_only(self):
        grant = self.store.grant(
            self.owner, self.device.device.device_id, "workspace.read",
            actor_id=self.owner, expires_in_seconds=600,
        )
        with self.assertRaises(sqlite3.IntegrityError):
            with sqlite3.connect(self.database) as db:
                db.execute(
                    "DELETE FROM device_capability_audit WHERE grant_id=?",
                    (grant["grant_id"],),
                )

    def test_empty_allowlist_fails_closed(self):
        empty = DeviceCapabilityGrantStore(self.database, self.pairing)
        self.assertFalse(empty.is_authorized(self.owner, self.device.device.device_id, "workspace.read"))


if __name__ == "__main__":
    unittest.main()
