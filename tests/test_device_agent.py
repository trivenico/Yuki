import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path

from core.device_agent import DeviceAgentService, heartbeat_to_dict
from core.device_pairing import DevicePairingService


class DeviceAgentServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "devices.sqlite"
        self.pairing = DevicePairingService(self.database)
        self.agent = DeviceAgentService(self.database, self.pairing)
        challenge = self.pairing.create_pairing_challenge("owner-a")
        self.credential = self.pairing.pair_device(challenge.code, "Yuki Desktop")

    def heartbeat(self, sequence=1, **kwargs):
        values = {
            "status": "idle",
            "capabilities": {
                "os": "Linux", "architecture": "x86_64", "cpu_cores": 12,
                "ram_total_bytes": 32_000_000, "ram_available_bytes": 20_000_000,
                "gpus": [{"name": "GPU", "memory_total_bytes": 8_000_000,
                          "memory_available_bytes": 6_000_000}],
                "storage_free_bytes": 100_000_000,
            },
        }
        values.update(kwargs)
        return self.agent.heartbeat(self.credential.token, sequence=sequence, **values)

    def test_authenticated_heartbeat_and_owner_scoped_listing(self):
        result = self.heartbeat()
        self.assertEqual(result.device_id, self.credential.device.device_id)
        self.assertTrue(result.online)
        self.assertEqual(self.agent.list_devices("owner-a"), [result])
        self.assertEqual(self.agent.list_devices("owner-b"), [])

    def test_sequence_prevents_replay_and_out_of_order_updates(self):
        self.heartbeat(sequence=5)
        for sequence in (5, 4):
            with self.subTest(sequence=sequence), self.assertRaisesRegex(ValueError, "stale_heartbeat"):
                self.heartbeat(sequence=sequence)
        self.assertEqual(self.agent.list_devices("owner-a")[0].sequence, 5)

    def test_revoked_device_cannot_send_heartbeat(self):
        self.heartbeat()
        self.assertTrue(self.agent.revoke_device("owner-a", self.credential.device.device_id))
        with self.assertRaises(PermissionError):
            self.heartbeat(sequence=2)
        self.assertEqual(self.agent.list_devices("owner-a"), [])

    def test_concurrent_heartbeat_and_revocation_are_serialized(self):
        self.heartbeat(sequence=1)
        barrier = threading.Barrier(3)
        heartbeat_result = []

        def send_heartbeat():
            barrier.wait(timeout=5)
            try:
                heartbeat_result.append(self.heartbeat(sequence=2))
            except PermissionError:
                heartbeat_result.append("revoked")

        def revoke():
            barrier.wait(timeout=5)
            return self.agent.revoke_device("owner-a", self.credential.device.device_id)

        heartbeat_thread = threading.Thread(target=send_heartbeat)
        revoke_thread = threading.Thread(target=lambda: heartbeat_result.append(revoke()))
        heartbeat_thread.start()
        revoke_thread.start()
        barrier.wait(timeout=5)
        heartbeat_thread.join(timeout=10)
        revoke_thread.join(timeout=10)
        self.assertFalse(heartbeat_thread.is_alive(), "heartbeat thread did not finish")
        self.assertFalse(revoke_thread.is_alive(), "revocation thread did not finish")
        self.assertIn(True, heartbeat_result)

        with self.assertRaises(PermissionError):
            self.heartbeat(sequence=3)
        self.assertEqual(self.agent.list_devices("owner-a"), [])
        with self.agent._connect() as db:
            row = db.execute(
                "SELECT sequence FROM device_agent_state WHERE device_id=?",
                (self.credential.device.device_id,),
            ).fetchone()
        self.assertIsNotNone(row, "revocation must retain heartbeat history for audit")
        self.assertIn(row["sequence"], (1, 2))

    def test_repair_creates_new_identity_without_resurrecting_old_heartbeat(self):
        old_device_id = self.credential.device.device_id
        self.heartbeat(sequence=7)
        self.assertTrue(self.agent.revoke_device("owner-a", old_device_id))

        challenge = self.pairing.create_pairing_challenge("owner-a")
        replacement = self.pairing.pair_device(challenge.code, "Yuki Desktop")
        self.assertNotEqual(replacement.device.device_id, old_device_id)
        self.assertEqual(self.agent.list_devices("owner-a"), [])

        replacement_result = self.agent.heartbeat(
            replacement.token,
            sequence=1,
            status="idle",
            capabilities={"cpu_millicores": 1000, "ram_total_bytes": 4096,
                          "ram_available_bytes": 2048, "gpus": []},
        )
        self.assertEqual(replacement_result.device_id, replacement.device.device_id)
        devices = self.agent.list_devices("owner-a")
        self.assertEqual([device.device_id for device in devices],
                         [replacement.device.device_id])
        with self.assertRaises(PermissionError):
            self.agent.heartbeat(
                self.credential.token, sequence=8, status="idle",
                capabilities={"cpu_millicores": 1000, "ram_total_bytes": 4096,
                              "ram_available_bytes": 2048, "gpus": []},
            )

    def test_invalid_device_token_is_rejected(self):
        with self.assertRaises(PermissionError):
            self.agent.heartbeat("invalid-token", sequence=1, status="idle", capabilities={})

    def test_capability_schema_rejects_unexpected_fields(self):
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(capabilities={"os": "Linux", "shell_command": "whoami"})

    def test_capability_schema_rejects_impossible_memory(self):
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(capabilities={"ram_total_bytes": 100, "ram_available_bytes": 200})

    def test_status_and_sequence_are_validated(self):
        with self.assertRaisesRegex(ValueError, "invalid_status"):
            self.heartbeat(status="execute")
        with self.assertRaisesRegex(ValueError, "invalid_sequence"):
            self.heartbeat(sequence=True)

    def test_cpu_millicores_are_accepted_and_bounded(self):
        result = self.heartbeat(capabilities={"cpu_millicores": 1500})
        self.assertEqual(result.capabilities["cpu_millicores"], 1500)
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(sequence=2, capabilities={"cpu_millicores": 4_096_001})

    def test_gpu_metadata_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(capabilities={"gpus": [{} for _ in range(9)]})

    def test_reservation_service_must_share_exact_pairing_authority(self):
        class ReservationAdapter:
            def __init__(self, pairing_service):
                self.pairing_service = pairing_service

            def _publish_capacity_for_device(self, *args, **kwargs):
                pass

            def _advance_capacity_sequence_for_device(self, *args, **kwargs):
                pass

            def revoke_device_reservations(self, *args, **kwargs):
                pass

        other_pairing = DevicePairingService(
            Path(self.temp.name) / "other-pairing.sqlite"
        )
        with self.assertRaisesRegex(
            ValueError,
            "reservation_service_must_use_configured_device_pairing",
        ):
            DeviceAgentService(
                self.database, self.pairing,
                reservation_service=ReservationAdapter(other_pairing),
            )

    def test_registry_must_share_pairing_database(self):
        with self.assertRaisesRegex(ValueError, "must_share_database"):
            DeviceAgentService(Path(self.temp.name) / "separate.sqlite", self.pairing)

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_registry_database_is_owner_only(self):
        self.assertEqual(stat.S_IMODE(self.database.stat().st_mode), 0o600)

    def test_serialized_report_has_only_declared_fields(self):
        result = heartbeat_to_dict(self.heartbeat())
        self.assertEqual(set(result), {
            "device_id", "status", "sequence", "reported_at", "last_seen_at",
            "capabilities", "online",
        })


if __name__ == "__main__":
    unittest.main()
