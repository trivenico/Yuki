import os
import sqlite3
from contextlib import closing
import stat
import tempfile
import threading
import unittest
from pathlib import Path

from core.device_agent import DeviceAgentService, heartbeat_to_dict
from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService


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

    def test_explicit_host_and_effective_capacity_fields_are_validated(self):
        result = self.heartbeat(capabilities={
            "host_cpu_cores": 8, "host_cpu_millicores": 8000,
            "effective_cpu_cores": 1, "effective_cpu_millicores": 1500,
            "cpu_cores": 1, "cpu_millicores": 1500,
            "host_ram_total_bytes": 16_000, "host_ram_available_bytes": 8_000,
            "effective_ram_limit_bytes": 2_000, "effective_ram_available_bytes": 1_000,
            "ram_total_bytes": 2_000, "ram_available_bytes": 1_000,
        })
        self.assertEqual(result.capabilities["host_cpu_cores"], 8)
        self.assertEqual(result.capabilities["effective_cpu_millicores"], 1500)
        self.assertEqual(result.capabilities["host_ram_total_bytes"], 16_000)
        self.assertEqual(result.capabilities["effective_ram_limit_bytes"], 2_000)

        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(sequence=2, capabilities={
                "host_ram_total_bytes": 100, "effective_ram_limit_bytes": 200,
            })
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(sequence=2, capabilities={
                "host_cpu_cores": 4, "host_cpu_millicores": 8000,
            })

    def test_cpu_millicores_are_accepted_and_bounded(self):
        result = self.heartbeat(capabilities={"cpu_cores": 1, "cpu_millicores": 1500})
        self.assertEqual(result.capabilities["cpu_millicores"], 1500)
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(sequence=2, capabilities={"cpu_millicores": 4_096_001})

    def test_integer_cpu_cores_must_not_overstate_fractional_capacity(self):
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(capabilities={"cpu_cores": 2, "cpu_millicores": 1500})
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(capabilities={"cpu_cores": 1, "cpu_millicores": 999})

    def test_effective_cpu_cannot_exceed_physical_host_millicores(self):
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(capabilities={
                "host_cpu_cores": 2, "host_cpu_millicores": 2000,
                "effective_cpu_cores": 2, "effective_cpu_millicores": 2500,
                "cpu_cores": 2, "cpu_millicores": 2500,
            })

    def test_effective_cpu_uses_host_core_fallback_when_millicores_absent(self):
        with self.assertRaisesRegex(ValueError, "invalid_capabilities"):
            self.heartbeat(capabilities={
                "host_cpu_cores": 2,
                "effective_cpu_cores": 2, "effective_cpu_millicores": 2500,
                "cpu_cores": 2, "cpu_millicores": 2500,
            })

    def test_fractional_effective_cpu_within_host_bound_is_accepted(self):
        result = self.heartbeat(capabilities={
            "host_cpu_cores": 8, "host_cpu_millicores": 8000,
            "effective_cpu_cores": 1, "effective_cpu_millicores": 1500,
            "cpu_cores": 1, "cpu_millicores": 1500,
        })
        self.assertEqual(result.capabilities["effective_cpu_millicores"], 1500)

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


    def test_revocation_fences_running_and_queued_inference_jobs(self):
        jobs = InferenceJobService(self.database, self.pairing)
        running = jobs.create_job(
            "owner-a", model_id="local/model",
            device_id=self.credential.device.device_id, input_text="running",
        )
        claim = jobs.claim_next(self.credential.token)
        self.assertEqual(claim.job_id, running.job_id)
        queued = jobs.create_job(
            "owner-a", model_id="local/model",
            device_id=self.credential.device.device_id, input_text="queued",
        )

        agent = DeviceAgentService(
            self.database, self.pairing, inference_job_service=jobs,
        )
        self.assertTrue(agent.revoke_device(
            "owner-a", self.credential.device.device_id,
        ))

        for job_id in (running.job_id, queued.job_id):
            with self.subTest(job_id=job_id):
                revoked = jobs.get_job("owner-a", job_id)
                self.assertEqual(revoked.status, "failed")
                self.assertEqual(revoked.error_code, "device_revoked")
                self.assertIsNone(revoked.lease_expires_at)
                self.assertIsNone(revoked.lease_token)
                with closing(sqlite3.connect(self.database)) as db:
                    lease_hash = db.execute(
                        "SELECT lease_token_hash FROM inference_jobs WHERE job_id=?",
                        (job_id,),
                    ).fetchone()[0]
                self.assertIsNone(lease_hash)

        with self.assertRaisesRegex(PermissionError, "invalid_device_credential"):
            jobs.renew_job_lease(
                self.credential.token, running.job_id,
                lease_token=claim.lease_token,
            )
        with self.assertRaisesRegex(PermissionError, "invalid_device_credential"):
            jobs.complete_job(
                self.credential.token, running.job_id,
                lease_token=claim.lease_token, result_text="late result",
            )

    def test_revocation_callback_failure_rolls_back_job_fencing(self):
        jobs = InferenceJobService(self.database, self.pairing)
        job = jobs.create_job(
            "owner-a", model_id="local/model",
            device_id=self.credential.device.device_id, input_text="still running",
        )
        claim = jobs.claim_next(self.credential.token)

        class FailingReservationAdapter:
            def __init__(self, pairing_service):
                self.pairing_service = pairing_service

            def _publish_capacity_for_device(self, *args, **kwargs):
                pass

            def _advance_capacity_sequence_for_device(self, *args, **kwargs):
                pass

            def revoke_device_reservations(self, *args, **kwargs):
                raise RuntimeError("reservation_revocation_failed")

        agent = DeviceAgentService(
            self.database, self.pairing,
            reservation_service=FailingReservationAdapter(self.pairing),
            inference_job_service=jobs,
        )
        with self.assertRaisesRegex(RuntimeError, "reservation_revocation_failed"):
            agent.revoke_device("owner-a", self.credential.device.device_id)

        self.assertTrue(self.pairing.owns_active_device(
            "owner-a", self.credential.device.device_id,
        ))
        current = jobs.get_job("owner-a", job.job_id)
        self.assertEqual(current.status, "running")
        self.assertEqual(current.lease_token, None)
        # The cross-database reservation callback failed, so the durable
        # revocation intent must remain pending and fence device traffic until
        # reconciliation. The old worker lease must not complete during that
        # uncertain interval, even though the paired-device row rolled back.
        with self.assertRaisesRegex(PermissionError, "device_revocation_pending"):
            jobs.complete_job(
                self.credential.token, job.job_id,
                lease_token=claim.lease_token, result_text="still authorized",
            )


    def test_revocation_preserves_unresolved_reservation_intent_for_reconciliation(self):
        class TestCipher:
            def encrypt(self, plaintext, *, associated_data):
                return "test-key", associated_data + b"\\x00" + plaintext

            def decrypt(self, key_id, ciphertext, *, associated_data):
                prefix = associated_data + b"\\x00"
                if key_id != "test-key" or not ciphertext.startswith(prefix):
                    raise ValueError("associated_data_mismatch")
                return ciphertext[len(prefix):]

        jobs = InferenceJobService(
            self.database, self.pairing, cipher=TestCipher(),
        )
        job = jobs.create_job(
            "owner-a", model_id="local/model",
            device_id=self.credential.device.device_id, input_text="reserved work",
        )
        claim = jobs.claim_next(self.credential.token)
        operation = jobs.begin_reservation_operation(
            "owner-a", job.job_id,
            device_id=self.credential.device.device_id,
            idempotency_key="revocation-unresolved-reserve",
            operation_kind="reserve",
            memory_bytes=4096, cpu_millicores=500, gpu_memory_bytes=0,
            lease_token=claim.lease_token,
        )
        agent = DeviceAgentService(
            self.database, self.pairing, inference_job_service=jobs,
        )

        self.assertTrue(agent.revoke_device(
            "owner-a", self.credential.device.device_id,
        ))

        pending = [
            item for item in jobs.list_pending_reservation_operations()
            if item.operation_id == operation.operation_id
        ]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].state, "pending")
        self.assertEqual(pending[0].operation_kind, "reserve")
        self.assertEqual(pending[0].error_code,
                         "device_revoked_reconciliation_required")
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT state, lease_token_hash FROM inference_reservation_operations "
                "WHERE operation_id=?", (operation.operation_id,),
            ).fetchone()
        self.assertEqual(row[0], "pending")
        self.assertIsNone(row[1])
        self.assertEqual(jobs.get_job("owner-a", job.job_id).error_code,
                         "device_revoked")

    def test_pending_revocation_history_is_explicit_and_offline(self):
        self.heartbeat(sequence=1)
        device_id = self.credential.device.device_id
        self.pairing.begin_device_revocation("owner-a", device_id)

        self.assertEqual(self.agent.list_devices("owner-a"), [])
        history = self.agent.list_device_history("owner-a")
        self.assertEqual(len(history), 1)
        self.assertFalse(history[0]["revoked"])
        self.assertTrue(history[0]["revocation_pending"])
        self.assertFalse(history[0]["online"])
        self.assertNotIn("token", history[0])
        self.assertNotIn("token_hash", history[0])

    def test_pending_revocation_blocks_device_heartbeat_until_reconciled(self):
        owner_id = "owner-a"
        device_id = self.credential.device.device_id
        self.heartbeat(sequence=1)
        self.pairing.begin_device_revocation(owner_id, device_id)

        self.assertEqual(self.agent.list_devices(owner_id), [])
        with self.assertRaisesRegex(PermissionError, "device_revocation_pending"):
            self.heartbeat(sequence=1)

        self.assertEqual(
            self.pairing.pending_device_revocations(),
            [(owner_id, device_id)],
        )
        result = self.agent.reconcile_device_revocations()
        self.assertEqual(result, {"completed": 1, "deferred": 0})
        self.assertEqual(self.pairing.pending_device_revocations(), [])

        with self.assertRaises(PermissionError):
            self.heartbeat(sequence=2)

    def test_revocation_ledger_failure_remains_pending_and_recovers_idempotently(self):
        class FailingReservationService:
            def __init__(self, pairing):
                self.pairing_service = pairing
                self.fail = True

            def _publish_capacity_for_device(self, *args, **kwargs):
                return None

            def _advance_capacity_sequence_for_device(self, *args, **kwargs):
                return None

            def revoke_device_reservations(self, owner_id, device_id):
                if self.fail:
                    raise OSError("reservation ledger unavailable")
                return 1

        reservations = FailingReservationService(self.pairing)
        agent = DeviceAgentService(
            self.database, self.pairing, reservation_service=reservations,
        )
        owner_id = "owner-a"
        device_id = self.credential.device.device_id

        with self.assertRaisesRegex(OSError, "ledger unavailable"):
            agent.revoke_device(owner_id, device_id)

        self.assertEqual(
            self.pairing.pending_device_revocations(),
            [(owner_id, device_id)],
        )
        with self.assertRaisesRegex(PermissionError, "device_revocation_pending"):
            self.heartbeat(sequence=1)

        reservations.fail = False
        self.assertEqual(
            agent.reconcile_device_revocations(),
            {"completed": 1, "deferred": 0},
        )
        self.assertEqual(self.pairing.pending_device_revocations(), [])
        self.assertFalse(agent.revoke_device(owner_id, device_id))
        self.assertEqual(self.pairing.pending_device_revocations(), [])


if __name__ == "__main__":
    unittest.main()
