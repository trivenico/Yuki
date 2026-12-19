"""Account-erasure tests for paired-device credentials."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.device_pairing import DevicePairingError, DevicePairingService


class DevicePairingErasureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp.name) / "devices.sqlite3")
        self.service = DevicePairingService(self.database)

    def tearDown(self):
        self.temp.cleanup()

    def _pair(self, owner, name):
        challenge = self.service.create_pairing_challenge(owner)
        return self.service.pair_device(challenge.code, name)

    def test_erasure_revokes_only_owner_devices_and_is_idempotent(self):
        owner_device = self._pair("owner-a", "Owner A PC")
        other_device = self._pair("owner-b", "Owner B PC")

        first = self.service.erase_owner_devices("owner-a", "erase-request-a")
        replay = self.service.erase_owner_devices("owner-a", "erase-request-a")

        self.assertTrue(first["verified"])
        self.assertTrue(first["pairing_disabled"])
        self.assertEqual(first["devices_revoked"], 1)
        self.assertEqual(replay["devices_revoked"], 0)
        self.assertEqual(replay["tombstone_request_id"], "erase-request-a")
        self.assertIsNone(self.service.authenticate_device(owner_device.token))
        self.assertIsNotNone(self.service.authenticate_device(other_device.token))
        self.assertEqual(self.service.list_devices("owner-a"), [])
        self.assertEqual(len(self.service.list_devices("owner-b")), 1)

    def test_erasure_invalidates_pending_challenges_and_prevents_repair(self):
        challenge = self.service.create_pairing_challenge("owner-a")
        self.service.erase_owner_devices("owner-a", "erase-request-a")
        with self.assertRaises(DevicePairingError):
            self.service.pair_device(challenge.code, "Late PC")
        with self.assertRaises(DevicePairingError):
            self.service.create_pairing_challenge("owner-a")

    def test_conflicting_erasure_request_is_rejected(self):
        self.service.erase_owner_devices("owner-a", "erase-request-a")
        with self.assertRaises(DevicePairingError):
            self.service.erase_owner_devices("owner-a", "different-request")

    def test_erasure_cancels_inference_jobs_and_invalidates_leases(self):
        device = self._pair("owner-a", "Owner A PC")
        import sqlite3
        db = sqlite3.connect(self.database)
        try:
            db.execute("""
                CREATE TABLE inference_jobs (
                    job_id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    lease_expires_at TEXT,
                    lease_token_hash TEXT,
                    error_code TEXT,
                    updated_at TEXT
                )
            """)
            db.execute(
                "INSERT INTO inference_jobs VALUES(?,?,?,?,?,?,?)",
                ("job-1", device.device.device_id, "running", "2099-01-01T00:00:00+00:00", "lease-hash", None, "old"),
            )
            db.commit()
        finally:
            db.close()

        result = self.service.erase_owner_devices("owner-a", "erase-request-a")
        db = sqlite3.connect(self.database)
        try:
            row = db.execute(
                "SELECT status, lease_expires_at, lease_token_hash, error_code FROM inference_jobs WHERE job_id='job-1'"
            ).fetchone()
        finally:
            db.close()
        self.assertEqual(result["inference_jobs_cancelled"], 1)
        self.assertEqual(row, ("cancelled", None, None, "owner_erasure_device_revoked"))


    def test_erasure_revokes_capability_grants_and_fences_device_task_leases(self):
        import sqlite3
        device = self._pair("owner-a", "Owner A PC")
        db = sqlite3.connect(self.database)
        try:
            db.executescript("""
                CREATE TABLE device_tasks (
                    task_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    status TEXT NOT NULL, error_code TEXT, result_json TEXT,
                    leased_device_id TEXT, lease_expires_at TEXT,
                    lease_token_hash TEXT, updated_at TEXT
                );
                CREATE TABLE device_capability_grants (
                    grant_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    device_id TEXT NOT NULL, capability TEXT NOT NULL,
                    revoked_at TEXT
                );
                CREATE TABLE device_capability_audit (
                    event_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL, device_id TEXT NOT NULL,
                    capability TEXT NOT NULL, actor_id TEXT NOT NULL,
                    event_type TEXT NOT NULL, occurred_at TEXT NOT NULL
                );
            """)
            db.executemany(
                "INSERT INTO device_tasks VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    ("queued-1", "owner-a", "queued", None, None, None, None, None, "old"),
                    ("running-1", "owner-a", "running", None, None, device.device.device_id,
                     "2099-01-01T00:00:00+00:00", "lease-hash", "old"),
                    ("foreign-1", "owner-b", "running", None, None, None,
                     "2099-01-01T00:00:00+00:00", "foreign-hash", "old"),
                ],
            )
            db.execute(
                "INSERT INTO device_capability_grants VALUES(?,?,?,?,NULL)",
                ("grant-1", "owner-a", device.device.device_id, "workspace.read"),
            )
            db.commit()
        finally:
            db.close()

        result = self.service.erase_owner_devices("owner-a", "erase-request-a")
        self.assertEqual(result["device_tasks_cancelled"], 1)
        self.assertEqual(result["device_task_leases_fenced"], 1)
        self.assertEqual(result["capability_grants_revoked"], 1)
        db = sqlite3.connect(self.database)
        try:
            tasks = dict(db.execute("SELECT task_id,status FROM device_tasks").fetchall())
            grant = db.execute(
                "SELECT revoked_at FROM device_capability_grants WHERE grant_id='grant-1'"
            ).fetchone()
            audit = db.execute(
                "SELECT actor_id,event_type FROM device_capability_audit WHERE grant_id='grant-1'"
            ).fetchone()
        finally:
            db.close()
        self.assertEqual(tasks["queued-1"], "cancelled")
        self.assertEqual(tasks["running-1"], "failed")
        self.assertEqual(tasks["foreign-1"], "running")
        self.assertIsNotNone(grant[0])
        self.assertEqual(audit, ("account-erasure:erase-request-a", "grant_revoked"))


if __name__ == "__main__":
    unittest.main()
