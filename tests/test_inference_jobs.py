import sqlite3
from contextlib import closing
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from core.device_resource_reservations import DeviceResourceReservationService, StaleReservation


class InferenceJobLeaseFencingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "yuki.sqlite"
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge("owner")
        self.device = self.pairing.pair_device(challenge.code, "worker")
        self.jobs = InferenceJobService(self.database, self.pairing)
        self.job = self.jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="hello",
        )

    def _expire(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                ("2000-01-01T00:00:00+00:00", self.job.job_id),
            )
            db.commit()

    def test_revoking_device_atomically_cancels_queued_and_running_jobs(self):
        running = self.jobs.claim_next(self.device.token)
        self.assertIsNotNone(running.lease_token)
        queued = self.jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="queued",
        )
        self.assertTrue(self.pairing.revoke_device(
            "owner", self.device.device.device_id,
        ))
        stored = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(stored.status, "cancelled")
        self.assertIsNone(stored.lease_token)
        self.assertIsNone(stored.lease_expires_at)
        queued_stored = self.jobs.get_job("owner", queued.job_id)
        self.assertEqual(queued_stored.status, "cancelled")
        self.assertEqual(queued_stored.error_code, "device_revoked")
        with self.assertRaisesRegex(PermissionError, "invalid_device_credential"):
            self.jobs.claim_next(self.device.token)

    def test_expired_claim_is_terminal_and_never_automatically_replayed(self):
        first = self.jobs.claim_next(self.device.token)
        self.assertIsNotNone(first.lease_token)
        self.assertNotIn("lease_token", first.public_dict())
        self.assertNotIn(first.lease_token, repr(first))
        self.assertIsNone(self.jobs.get_job("owner", self.job.job_id).lease_token)

        with closing(sqlite3.connect(self.database)) as db:
            stored = db.execute(
                "SELECT lease_token_hash FROM inference_jobs WHERE job_id=?",
                (self.job.job_id,),
            ).fetchone()[0]
        self.assertNotEqual(stored, first.lease_token)
        self._expire()

        self.assertIsNone(self.jobs.claim_next(self.device.token))
        expired = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(expired.status, "failed")
        self.assertEqual(expired.error_code, "worker_lease_expired_no_replay")
        self.assertIsNone(expired.lease_token)
        self.assertIsNone(expired.lease_expires_at)

        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token=first.lease_token, result_text="stale",
            )
        self.assertIsNone(self.jobs.claim_next(self.device.token))
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "failed")

    def test_exact_active_claim_token_can_renew_lease(self):
        claimed = self.jobs.claim_next(self.device.token)
        self.assertTrue(self.jobs.renew_job_lease(
            self.device.token, self.job.job_id, lease_token=claimed.lease_token,
        ))
        stored = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(stored.status, "running")
        self.assertIsNone(stored.lease_token)

    def test_stale_expired_or_wrong_claim_cannot_renew_lease(self):
        claimed = self.jobs.claim_next(self.device.token)
        self.assertFalse(self.jobs.renew_job_lease(
            self.device.token, self.job.job_id, lease_token="z" * 43,
        ))
        self._expire()
        self.assertFalse(self.jobs.renew_job_lease(
            self.device.token, self.job.job_id, lease_token=claimed.lease_token,
        ))
        with self.assertRaisesRegex(PermissionError, "invalid_device_credential"):
            self.jobs.renew_job_lease("x" * 40, self.job.job_id, lease_token=claimed.lease_token)

    def test_cancel_revokes_inflight_lease_token(self):
        claimed = self.jobs.claim_next(self.device.token)
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token=claimed.lease_token, result_text="late",
            )
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "cancelled")

    def test_wrong_lease_token_cannot_complete_job(self):
        claimed = self.jobs.claim_next(self.device.token)
        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token="z" * 43, result_text="forged",
            )
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "running")

    def test_injected_clock_makes_expiry_and_stale_completion_deterministic(self):
        # setUp creates a queued job; retire it so this test claims only the
        # job whose expiry is controlled by the injected clock.
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        current = [datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)]
        jobs = InferenceJobService(
            self.database, self.pairing, lease_seconds=15,
            clock=lambda: current[0],
        )
        job = jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="slow inference",
        )
        claim = jobs.claim_next(self.device.token)
        self.assertEqual(claim.job_id, job.job_id)
        self.assertEqual(
            jobs.get_job("owner", job.job_id).status, "running",
        )

        current[0] += timedelta(seconds=16)
        self.assertIsNone(jobs.claim_next(self.device.token))
        expired = jobs.get_job("owner", job.job_id)
        self.assertEqual(expired.status, "failed")
        self.assertEqual(
            expired.error_code, "worker_lease_expired_no_replay",
        )
        with self.assertRaisesRegex(ValueError, "not_owned"):
            jobs.complete_job(
                self.device.token, job.job_id,
                lease_token=claim.lease_token, result_text="late result",
            )
        self.assertEqual(
            jobs.get_job("owner", job.job_id).status, "failed",
        )

    def test_injected_clock_controls_lease_renewal_and_completion(self):
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        current = [datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)]
        jobs = InferenceJobService(
            self.database, self.pairing, lease_seconds=15,
            clock=lambda: current[0],
        )
        job = jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="renew me",
        )
        claim = jobs.claim_next(self.device.token)
        self.assertEqual(claim.job_id, job.job_id)
        initial_expiry = datetime.fromisoformat(claim.lease_expires_at)

        current[0] += timedelta(seconds=5)
        self.assertTrue(jobs.renew_job_lease(
            self.device.token, job.job_id, lease_token=claim.lease_token,
        ))
        renewed = jobs.get_job("owner", job.job_id)
        renewed_expiry = datetime.fromisoformat(renewed.lease_expires_at)
        self.assertGreater(renewed_expiry, initial_expiry)
        self.assertEqual(
            renewed_expiry, current[0] + timedelta(seconds=jobs.lease_seconds),
        )

        # Completion remains valid after the original expiry, but before the
        # renewed expiry; this proves renewal and completion share the injected
        # clock rather than consulting wall-clock time independently.
        current[0] = initial_expiry + timedelta(seconds=1)
        completed = jobs.complete_job(
            self.device.token, job.job_id,
            lease_token=claim.lease_token, result_text="completed after renewal",
        )
        self.assertEqual(completed.status, "succeeded")
        self.assertEqual(completed.result_text, "completed after renewal")

    def test_injected_clock_rejects_naive_and_non_datetime_values(self):
        invalid_values = (
            datetime(2026, 12, 20, 12, 0),
            "2026-12-20T12:00:00Z",
        )
        for value in invalid_values:
            with self.subTest(value=value):
                jobs = InferenceJobService(
                    self.database, self.pairing, clock=lambda: value,
                )
                with self.assertRaisesRegex(
                    ValueError, "inference_clock_must_return_timezone_aware_datetime",
                ):
                    jobs.create_job(
                        "owner", model_id="local/model",
                        device_id=self.device.device.device_id, input_text="clock check",
                    )

    def test_first_expired_worker_lease_is_terminal_without_retry_budget(self):
        claimed = self.jobs.claim_next(self.device.token)
        self.assertIsNotNone(claimed)
        self._expire()
        self.assertIsNone(self.jobs.claim_next(self.device.token))
        stored = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(stored.status, "failed")
        self.assertEqual(stored.error_code, "worker_lease_expired_no_replay")


class InferenceJobReservationFenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "devices.sqlite"
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge("owner")
        self.device = self.pairing.pair_device(challenge.code, "reservation-worker")
        self.reservations = DeviceResourceReservationService(
            Path(self.tmp.name) / "reservations.sqlite",
        )
        self.reservations.publish_capacity(
            "owner", self.device.device.device_id,
            memory_bytes=1_000_000, cpu_millicores=10_000,
            gpu_memory_bytes=1_000_000,
        )
        self.jobs = InferenceJobService(
            self.database, self.pairing, reservation_service=self.reservations,
        )
        self.job = self.jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="reserved task",
        )

    def _reserve_and_bind(self):
        reservation = self.reservations.reserve(
            "owner", self.device.device.device_id, self.job.job_id,
            memory_bytes=100, cpu_millicores=100, gpu_memory_bytes=0,
            idempotency_key="reserve-" + self.job.job_id,
        )
        bound = self.jobs.bind_reservation(
            "owner", self.job.job_id, reservation_id=reservation.reservation_id,
            fencing_token=reservation.fencing_token,
        )
        return reservation, bound

    def test_reserve_response_loss_is_recovered_from_durable_intent(self):
        original_reserve = self.reservations.reserve
        original_lookup = self.reservations.get_reservation_by_idempotency_key
        lookup_calls = [0]

        def reserve_then_lose_response(*args, **kwargs):
            original_reserve(*args, **kwargs)
            raise RuntimeError("simulated response loss")

        def lookup_with_one_outage(*args, **kwargs):
            lookup_calls[0] += 1
            # Initial lookup says absent; lookup after the committed reserve
            # is unavailable, leaving the durable intent for a later process.
            if lookup_calls[0] == 2:
                raise RuntimeError("simulated ledger read outage")
            return original_lookup(*args, **kwargs)

        self.reservations.reserve = reserve_then_lose_response
        self.reservations.get_reservation_by_idempotency_key = lookup_with_one_outage
        job = self.jobs.create_reserved_job(
            "owner", model_id="local/model", device_id=self.device.device.device_id,
            input_text="recover me", memory_bytes=100, cpu_millicores=100,
            gpu_memory_bytes=0, idempotency_key="durable-create-1",
        )
        self.assertEqual(job.status, "queued")
        self.assertIsNone(job.reservation_id)

        self.reservations.reserve = original_reserve
        self.reservations.get_reservation_by_idempotency_key = original_lookup
        restarted = InferenceJobService(
            self.database, self.pairing, reservation_service=self.reservations,
        )
        self.assertEqual(restarted.reconcile_pending_reservation_intents(limit=10), 1)
        recovered = restarted.get_job("owner", job.job_id)
        self.assertIsNotNone(recovered.reservation_id)
        self.assertEqual(recovered.status, "queued")
        claimed = restarted.claim_next(self.device.token)
        self.assertEqual(claimed.job_id, job.job_id)

    def test_cancellation_during_reserve_releases_orphaned_capacity(self):
        original_reserve = self.reservations.reserve
        observed = {}

        def reserve_then_cancel(*args, **kwargs):
            reservation = original_reserve(*args, **kwargs)
            owner_id, _device_id, job_id = args[:3]
            observed["reservation"] = reservation
            self.assertTrue(self.jobs.cancel_job(owner_id, job_id))
            return reservation

        self.reservations.reserve = reserve_then_cancel
        try:
            job = self.jobs.create_reserved_job(
                "owner", model_id="local/model",
                device_id=self.device.device.device_id,
                input_text="cancel while reservation admission is in flight",
                memory_bytes=100, cpu_millicores=100,
                idempotency_key="cancel-during-reserve",
            )
        finally:
            self.reservations.reserve = original_reserve

        self.assertEqual(job.status, "cancelled")
        reservation = observed["reservation"]
        ledger = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )
        self.assertEqual(ledger["status"], "released")
        with closing(sqlite3.connect(self.database)) as db:
            intent = db.execute(
                "SELECT status,reservation_id,fencing_token "
                "FROM inference_reservation_intents WHERE owner_id=? AND idempotency_key=?",
                ("owner", "cancel-during-reserve"),
            ).fetchone()
        self.assertEqual(intent[0], "completed")
        # A terminal job is deliberately never bound to the released capacity.
        self.assertIsNone(intent[1])
        self.assertIsNone(intent[2])

    def test_cancelled_pending_intent_does_not_allocate_capacity(self):
        original_reserve = self.reservations.reserve
        def unavailable(*args, **kwargs):
            raise RuntimeError("temporary capacity store outage")
        self.reservations.reserve = unavailable
        job = self.jobs.create_reserved_job(
            "owner", model_id="local/model", device_id=self.device.device.device_id,
            input_text="cancel before allocation", memory_bytes=100,
            cpu_millicores=100, idempotency_key="cancel-before-reserve",
        )
        self.assertIsNone(job.reservation_id)
        self.assertTrue(self.jobs.cancel_job("owner", job.job_id))
        self.reservations.reserve = original_reserve
        self.assertEqual(self.jobs.reconcile_pending_reservation_intents(limit=10), 1)
        self.assertIsNone(self.reservations.get_reservation_by_idempotency_key(
            "owner", "cancel-before-reserve",
        ))
        self.assertEqual(self.jobs.get_job("owner", job.job_id).status, "cancelled")

    def test_reserved_job_idempotency_key_rejects_changed_request(self):
        args = dict(
            model_id="local/model", device_id=self.device.device.device_id,
            input_text="same request", memory_bytes=100, cpu_millicores=100,
            idempotency_key="stable-reserved-create",
        )
        first = self.jobs.create_reserved_job("owner", **args)
        second = self.jobs.create_reserved_job("owner", **args)
        self.assertEqual(second.job_id, first.job_id)
        changed = dict(args, input_text="different request")
        with self.assertRaisesRegex(ValueError, "idempotency_key_reused"):
            self.jobs.create_reserved_job("owner", **changed)

    def test_unbound_jobs_are_not_claimed_when_reservations_are_configured(self):
        self.assertIsNone(self.jobs.claim_next(self.device.token))
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "queued")

    def test_unbound_job_can_be_cancelled_without_a_ledger_release(self):
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "cancelled")

    def test_binding_requires_exact_owner_device_task_and_generation(self):
        reservation = self.reservations.reserve(
            "owner", self.device.device.device_id, self.job.job_id,
            memory_bytes=100, cpu_millicores=100, idempotency_key="bind-exact",
        )
        with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
            self.jobs.bind_reservation(
                "owner", self.job.job_id, reservation_id=reservation.reservation_id,
                fencing_token=reservation.fencing_token + 1,
            )
        bound = self.jobs.bind_reservation(
            "owner", self.job.job_id, reservation_id=reservation.reservation_id,
            fencing_token=reservation.fencing_token,
        )
        self.assertEqual(bound.reservation_id, reservation.reservation_id)
        self.assertEqual(bound.reservation_fencing_token, reservation.fencing_token)

    def test_binding_same_active_reservation_generation_is_idempotent(self):
        reservation, first = self._reserve_and_bind()
        second = self.jobs.bind_reservation(
            "owner", self.job.job_id, reservation_id=reservation.reservation_id,
            fencing_token=reservation.fencing_token,
        )
        self.assertEqual(second.reservation_id, first.reservation_id)
        self.assertEqual(
            second.reservation_fencing_token, first.reservation_fencing_token,
        )
        self.assertEqual(second.status, "queued")

    def test_binding_rejects_a_different_generation_after_initial_bind(self):
        reservation, _ = self._reserve_and_bind()
        with self.assertRaisesRegex(ValueError, "job_reservation_binding_conflict"):
            self.jobs.bind_reservation(
                "owner", self.job.job_id, reservation_id=reservation.reservation_id,
                fencing_token=reservation.fencing_token + 1,
            )

    def test_claim_renew_and_completion_are_fenced_and_release_capacity(self):
        reservation, _ = self._reserve_and_bind()
        claim = self.jobs.claim_next(self.device.token)
        self.assertEqual(claim.job_id, self.job.job_id)
        before_renewal = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )["expires_at"]
        self.assertTrue(self.jobs.renew_job_lease(
            self.device.token, claim.job_id, lease_token=claim.lease_token,
        ))
        after_renewal = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )["expires_at"]
        self.assertGreaterEqual(after_renewal, before_renewal)
        completed = self.jobs.complete_job(
            self.device.token, claim.job_id, lease_token=claim.lease_token,
            result_text="done",
        )
        self.assertEqual(completed.status, "succeeded")
        stored = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )
        self.assertEqual(stored["status"], "released")

    def test_completion_release_response_loss_is_reconciled_from_durable_outbox(self):
        reservation, _ = self._reserve_and_bind()
        claim = self.jobs.claim_next(self.device.token)
        original_release = self.reservations.release_active_reservation

        def release_then_lose_response(*args, **kwargs):
            original_release(*args, **kwargs)
            raise RuntimeError("simulated_response_loss_after_ledger_commit")

        self.reservations.release_active_reservation = release_then_lose_response
        completed = self.jobs.complete_job(
            self.device.token, self.job.job_id,
            lease_token=claim.lease_token, result_text="durable result",
        )
        self.assertEqual(completed.status, "succeeded")
        self.assertEqual(completed.result_text, "durable result")
        stored = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )
        self.assertEqual(stored["status"], "released")
        with closing(sqlite3.connect(self.database)) as db:
            operation = db.execute(
                "SELECT status FROM inference_reservation_operations WHERE operation_id=?",
                ("complete:" + self.job.job_id,),
            ).fetchone()[0]
        self.assertEqual(operation, "pending")

        self.reservations.release_active_reservation = original_release
        restarted_jobs = InferenceJobService(
            self.database, self.pairing, reservation_service=self.reservations,
        )
        self.assertEqual(
            restarted_jobs.reconcile_pending_reservation_operations(owner_id="owner"),
            1,
        )
        with closing(sqlite3.connect(self.database)) as db:
            operation = db.execute(
                "SELECT status FROM inference_reservation_operations WHERE operation_id=?",
                ("complete:" + self.job.job_id,),
            ).fetchone()[0]
        self.assertEqual(operation, "completed")
        recovered = restarted_jobs.get_job("owner", self.job.job_id)
        self.assertEqual(recovered.status, "succeeded")
        self.assertEqual(recovered.result_text, "durable result")

    def test_cancel_release_response_loss_is_reconciled_from_durable_outbox(self):
        reservation, _ = self._reserve_and_bind()
        original_release = self.reservations.release_active_reservation

        def release_then_lose_response(*args, **kwargs):
            original_release(*args, **kwargs)
            raise RuntimeError("simulated_response_loss_after_ledger_commit")

        self.reservations.release_active_reservation = release_then_lose_response
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "cancelled")
        stored = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )
        self.assertEqual(stored["status"], "released")
        with closing(sqlite3.connect(self.database)) as db:
            state = db.execute(
                "SELECT status FROM inference_reservation_operations WHERE operation_id=?",
                ("cancel:" + self.job.job_id,),
            ).fetchone()[0]
        self.assertEqual(state, "pending")

        self.reservations.release_active_reservation = original_release
        # A newly constructed service models process restart: the pending
        # operation is recovered from the durable jobs database, not memory.
        restarted_jobs = InferenceJobService(
            self.database, self.pairing, reservation_service=self.reservations,
        )
        self.assertEqual(
            restarted_jobs.reconcile_pending_reservation_operations(owner_id="owner"),
            1,
        )
        with closing(sqlite3.connect(self.database)) as db:
            state = db.execute(
                "SELECT status FROM inference_reservation_operations WHERE operation_id=?",
                ("cancel:" + self.job.job_id,),
            ).fetchone()[0]
        self.assertEqual(state, "completed")

    def test_cancel_releases_exact_reservation_generation(self):
        reservation, _ = self._reserve_and_bind()
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        stored = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )
        self.assertEqual(stored["status"], "released")
        self.assertIsNone(self.jobs.claim_next(self.device.token))

    def test_expired_worker_claim_releases_its_exact_reservation(self):
        reservation, _ = self._reserve_and_bind()
        claimed = self.jobs.claim_next(self.device.token)
        self.assertEqual(claimed.job_id, self.job.job_id)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                ("2000-01-01T00:00:00+00:00", self.job.job_id),
            )
            db.commit()

        self.assertIsNone(self.jobs.claim_next(self.device.token))
        failed = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.error_code, "worker_lease_expired_no_replay")
        stored = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )
        self.assertEqual(stored["status"], "released")
        with closing(sqlite3.connect(self.database)) as db:
            operation = db.execute(
                "SELECT status FROM inference_reservation_operations WHERE operation_id=?",
                ("expire:" + self.job.job_id,),
            ).fetchone()[0]
        self.assertEqual(operation, "completed")

    def test_expired_worker_release_retries_after_reservation_ledger_outage(self):
        reservation, _ = self._reserve_and_bind()
        claimed = self.jobs.claim_next(self.device.token)
        self.assertEqual(claimed.job_id, self.job.job_id)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                ("2000-01-01T00:00:00+00:00", self.job.job_id),
            )
            db.commit()

        original_lookup = self.reservations.get_reservation_by_id
        lookups = [0]

        def fail_once(owner_id, reservation_id):
            lookups[0] += 1
            if lookups[0] == 1:
                raise RuntimeError("simulated_reservation_ledger_outage")
            return original_lookup(owner_id, reservation_id)

        self.reservations.get_reservation_by_id = fail_once
        self.assertIsNone(self.jobs.claim_next(self.device.token))
        failed = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(failed.status, "failed")
        with closing(sqlite3.connect(self.database)) as db:
            state = db.execute(
                "SELECT status FROM inference_reservation_operations WHERE operation_id=?",
                ("expire:" + self.job.job_id,),
            ).fetchone()[0]
        self.assertEqual(state, "pending")

        self.reservations.get_reservation_by_id = original_lookup
        # Recreate the job service to prove the pending release is durable
        # across a process restart rather than only retryable in-memory.
        restarted = InferenceJobService(
            self.database, self.pairing, reservation_service=self.reservations,
        )
        self.assertIsNone(restarted.claim_next(self.device.token))
        stored = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )
        self.assertEqual(stored["status"], "released")
        with closing(sqlite3.connect(self.database)) as db:
            state = db.execute(
                "SELECT status FROM inference_reservation_operations WHERE operation_id=?",
                ("expire:" + self.job.job_id,),
            ).fetchone()[0]
        self.assertEqual(state, "completed")

    def test_expired_reservation_blocks_claim_without_replay(self):
        reservation, _ = self._reserve_and_bind()
        with closing(sqlite3.connect(self.reservations.path)) as db:
            db.execute(
                "UPDATE resource_reservations SET expires_at=? WHERE reservation_id=?",
                ("2000-01-01T00:00:00+00:00", reservation.reservation_id),
            )
            db.commit()
        self.assertIsNone(self.jobs.claim_next(self.device.token))
        stored = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(stored.status, "failed")
        self.assertEqual(stored.error_code, "reservation_invalid")

    def test_cancel_succeeds_after_exact_reservation_generation_expires(self):
        reservation, _ = self._reserve_and_bind()
        with closing(sqlite3.connect(self.reservations.path)) as db:
            db.execute(
                "UPDATE resource_reservations SET expires_at=? WHERE reservation_id=?",
                ("2000-01-01T00:00:00+00:00", reservation.reservation_id),
            )
            db.commit()
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        stored_job = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(stored_job.status, "cancelled")
        stored_reservation = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )
        # Never claim a stale reservation was released: it remains an expired
        # ledger record and cannot pass the active-generation fence.
        self.assertEqual(stored_reservation["status"], "active")
        with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
            self.reservations.with_active_reservation(
                "owner", self.device.device.device_id, self.job.job_id,
                reservation.reservation_id, reservation.fencing_token,
                lambda row: self.fail("expired reservation callback must not run"),
            )

    def test_reservation_release_callback_failure_rolls_back_both_states(self):
        reservation, _ = self._reserve_and_bind()
        with self.assertRaisesRegex(RuntimeError, "simulated_job_write_failure"):
            self.reservations.release_active_reservation(
                "owner", self.device.device.device_id, self.job.job_id,
                reservation.reservation_id, reservation.fencing_token,
                lambda row: (_ for _ in ()).throw(RuntimeError("simulated_job_write_failure")),
            )
        stored = self.reservations.get_reservation_by_id(
            "owner", reservation.reservation_id,
        )
        self.assertEqual(stored["status"], "active")
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "queued")


    def test_cancel_release_outage_before_ledger_commit_recovers_after_restart(self):
        reservation, _ = self._reserve_and_bind()
        original_release = self.reservations.release_active_reservation

        def ledger_unavailable(*args, **kwargs):
            raise OSError("simulated_reservation_ledger_unavailable")

        self.reservations.release_active_reservation = ledger_unavailable
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "cancelled")
        self.assertEqual(
            self.reservations.get_reservation_by_id(
                "owner", reservation.reservation_id,
            )["status"],
            "active",
        )
        with closing(sqlite3.connect(self.database)) as db:
            state = db.execute(
                "SELECT status FROM inference_reservation_operations WHERE operation_id=?",
                ("cancel:" + self.job.job_id,),
            ).fetchone()[0]
        self.assertEqual(state, "pending")

        self.reservations.release_active_reservation = original_release
        restarted_jobs = InferenceJobService(
            self.database, self.pairing, reservation_service=self.reservations,
        )
        self.assertEqual(
            restarted_jobs.reconcile_pending_reservation_operations(owner_id="owner"),
            1,
        )
        self.assertEqual(
            self.reservations.get_reservation_by_id(
                "owner", reservation.reservation_id,
            )["status"],
            "released",
        )
        with closing(sqlite3.connect(self.database)) as db:
            state = db.execute(
                "SELECT status FROM inference_reservation_operations WHERE operation_id=?",
                ("cancel:" + self.job.job_id,),
            ).fetchone()[0]
        self.assertEqual(state, "completed")


class _MemoryKeyProvider:
    def __init__(self):
        self.keys = {"test-aes-key-1": b"\x11" * 32}
        self.active = "test-aes-key-1"

    def current_key(self):
        return self.active, self.keys[self.active]

    def get_key(self, key_id):
        return self.keys[key_id]


class InferencePayloadEncryptionTests(unittest.TestCase):
    def setUp(self):
        from core.oauth_aead import AESGCMCredentialCipher
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "encrypted.sqlite"
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge("owner")
        self.device = self.pairing.pair_device(challenge.code, "worker")
        self.provider = _MemoryKeyProvider()
        self.cipher = AESGCMCredentialCipher(self.provider, max_plaintext_bytes=300_000)
        self.jobs = InferenceJobService(self.database, self.pairing, cipher=self.cipher)

    def test_prompt_and_result_are_encrypted_at_rest_and_survive_restart(self):
        job = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="private prompt")
        claimed = self.jobs.claim_next(self.device.token)
        completed = self.jobs.complete_job(self.device.token, job.job_id,
            lease_token=claimed.lease_token, result_text="private result")
        self.assertEqual(completed.input_text, "private prompt")
        self.assertEqual(completed.result_text, "private result")
        self.assertNotIn("private prompt", repr(completed))
        self.assertNotIn("private result", repr(completed))
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("""SELECT input_text,result_text,input_ciphertext,result_ciphertext
                FROM inference_jobs WHERE job_id=?""", (job.job_id,)).fetchone()
        self.assertEqual(row[0], "")
        self.assertIsNone(row[1])
        self.assertNotIn(b"private prompt", bytes(row[2]))
        self.assertNotIn(b"private result", bytes(row[3]))
        restarted = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        stored = restarted.get_job("owner", job.job_id)
        self.assertEqual(stored.input_text, "private prompt")
        self.assertEqual(stored.result_text, "private result")

    def test_ciphertext_is_bound_to_job_and_field(self):
        first = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="first prompt")
        second = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="second prompt")
        with closing(sqlite3.connect(self.database)) as db:
            ciphertext = db.execute("SELECT input_ciphertext FROM inference_jobs WHERE job_id=?",
                                    (first.job_id,)).fetchone()[0]
            db.execute("UPDATE inference_jobs SET input_ciphertext=? WHERE job_id=?",
                        (ciphertext, second.job_id))
            db.commit()
        with self.assertRaisesRegex(ValueError, "decryption_failed"):
            self.jobs.get_job("owner", second.job_id)

    def test_legacy_plaintext_rows_are_migrated_transactionally(self):
        legacy = InferenceJobService(self.database, self.pairing)
        job = legacy.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="legacy prompt")
        migrated = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        self.assertEqual(migrated.get_job("owner", job.job_id).input_text, "legacy prompt")
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("SELECT input_text,input_ciphertext FROM inference_jobs WHERE job_id=?",
                             (job.job_id,)).fetchone()
        self.assertEqual(row[0], "")
        self.assertIsNotNone(row[1])

    def test_encrypted_payload_fails_closed_without_key_provider(self):
        job = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="secret")
        plaintext_reader = InferenceJobService(self.database, self.pairing)
        with self.assertRaisesRegex(ValueError, "key_unavailable"):
            plaintext_reader.get_job("owner", job.job_id)


if __name__ == "__main__":
    unittest.main()
