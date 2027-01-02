import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from core.device_pairing import DevicePairingService
from core.device_agent import DeviceAgentService
from core.auth import BuiltInAuthService
from core.device_resource_reservations import DeviceResourceReservationService, StaleReservation
from core.inference_jobs import InferenceJobService, _stamp


class _ReservationJournalTestCipher:
    """Real AEAD test cipher; never use a plaintext passthrough as encryption."""

    _key = b"Yuki reservation journal test key!!"[:32]

    def encrypt(self, plaintext, *, associated_data):
        import os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = os.urandom(12)
        ciphertext = AESGCM(self._key).encrypt(nonce, plaintext, associated_data)
        return "test-aesgcm-v1", nonce + ciphertext

    def decrypt(self, key_id, ciphertext, *, associated_data):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if key_id != "test-aesgcm-v1" or len(ciphertext) < 28:
            raise ValueError("invalid_test_ciphertext")
        try:
            return AESGCM(self._key).decrypt(
                ciphertext[:12], ciphertext[12:], associated_data
            )
        except Exception as exc:
            # Keep the test cipher's public error contract aligned with the
            # production cipher adapter for authenticated-data mismatches.
            from cryptography.exceptions import InvalidTag

            if isinstance(exc, InvalidTag):
                raise ValueError("associated_data_mismatch") from None
            raise


class InferenceJobReservationBindingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.database = root / "devices.sqlite"
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.auth.bootstrap_admin("owner", "A sufficiently secure password 1!")
        self.session = self.auth.authenticate("owner", "A sufficiently secure password 1!")
        self.owner_id = self.session.user.user_id
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge(self.owner_id)
        self.device = self.pairing.pair_device(challenge.code, "worker")
        self.reservations = DeviceResourceReservationService(
            str(root / "reservations.sqlite"), self.auth, self.pairing,
        )
        self.agent = DeviceAgentService(
            self.database, self.pairing, reservation_service=self.reservations,
        )
        self._heartbeat_sequence = 1
        self.agent.heartbeat(
            self.device.token, sequence=self._heartbeat_sequence, status="idle",
            capabilities={
                "ram_available_bytes": 10_000,
                "cpu_millicores": 10_000,
                "gpus": [{"memory_available_bytes": 10_000}],
            },
        )
        self.jobs = InferenceJobService(
            self.database, self.pairing, reservation_service=self.reservations,
        )
        self.job = self.jobs.create_job(
            self.owner_id, model_id="local/model",
            device_id=self.device.device.device_id, input_text="reservation-bound",
        )

    def test_reservation_and_worker_lease_durations_must_match(self):
        shorter_reservation = DeviceResourceReservationService(
            str(Path(self.tmp.name) / "short-reservations.sqlite"),
            self.auth, self.pairing, lease_seconds=60,
        )
        with self.assertRaisesRegex(
            ValueError, "reservation_and_job_lease_durations_must_match",
        ):
            InferenceJobService(
                self.database, self.pairing,
                lease_seconds=120, reservation_service=shorter_reservation,
            )

    def _refresh_device_heartbeat(self):
        """Keep the fixture device online at the point each reservation is requested."""
        self._heartbeat_sequence += 1
        self.agent.heartbeat(
            self.device.token, sequence=self._heartbeat_sequence, status="idle",
            capabilities={
                "ram_available_bytes": 10_000,
                "cpu_millicores": 10_000,
                "gpus": [{"memory_available_bytes": 10_000}],
            },
        )

    def _reserve_and_bind(self):
        self._refresh_device_heartbeat()
        reservation = self.reservations.reserve(
            self.session.token, self.device.device.device_id, self.job.job_id,
            memory_bytes=100, cpu_millicores=100, gpu_memory_bytes=0,
            idempotency_key="job-reservation",
            reservation_secret="job-reservation-secret-with-sufficient-entropy",
        )
        bound = self.jobs.bind_reservation(
            self.owner_id, self.job.job_id,
            reservation_id=reservation.reservation_id,
            fencing_token=reservation.fencing_token,
        )
        return reservation, bound

    def test_provider_outcome_rejects_unencodable_reservation_secret(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=_ReservationJournalTestCipher(),
        )
        claimed = jobs.claim_next(self.device.token)
        self.assertIsNotNone(claimed)
        operation = jobs.begin_reservation_operation(
            self.owner_id, claimed.job_id,
            device_id=self.device.device.device_id,
            idempotency_key="malformed-provider-outcome-secret",
            operation_kind="reserve",
            lease_token=claimed.lease_token,
        )
        for invalid_secret in (chr(0xD800), "x" * 4097, "", "short", "é" * 32, "x" * 257):
            with self.subTest(secret_length=len(invalid_secret)):
                with self.assertRaisesRegex(ValueError, "invalid_reservation_secret"):
                    jobs.record_reservation_operation_outcome(
                        self.owner_id, operation.operation_id,
                        lease_token=claimed.lease_token,
                        reservation_id="00000000000000000000000000000041",
                        fencing_token=41,
                        reservation_secret=invalid_secret,
                    )
        with self.assertRaisesRegex(ValueError, "invalid_owner"):
            jobs.record_reservation_operation_outcome(
                "owner-" + chr(0xD800), operation.operation_id,
                lease_token=claimed.lease_token,
                reservation_id="00000000000000000000000000000041",
                fencing_token=41,
            )
        pending = jobs.get_reservation_operation(self.owner_id, operation.operation_id)
        self.assertEqual(pending.state, "pending")
        self.assertIsNone(pending.reservation_id)

    def test_unbound_job_is_never_claimed(self):
        self.assertIsNone(self.jobs.claim_next(self.device.token))
        self.assertEqual(self.jobs.get_job(self.owner_id, self.job.job_id).status, "queued")

    def test_create_job_rejects_unencodable_owner_and_input_before_sqlite(self):
        with self.assertRaisesRegex(ValueError, "invalid_owner"):
            self.jobs.create_job(
                self.owner_id + chr(0xD800), model_id="local/model",
                device_id=self.device.device.device_id, input_text="valid",
            )
        with self.assertRaisesRegex(ValueError, "invalid_input"):
            self.jobs.create_job(
                self.owner_id, model_id="local/model",
                device_id=self.device.device.device_id, input_text="bad-" + chr(0xD800),
            )
        self.assertEqual(
            self.jobs.get_job(self.owner_id, self.job.job_id).status, "queued",
        )

    def test_binding_same_active_reservation_is_idempotent(self):
        reservation, first = self._reserve_and_bind()
        second = self.jobs.bind_reservation(
            self.owner_id, self.job.job_id,
            reservation_id=reservation.reservation_id,
            fencing_token=reservation.fencing_token,
        )
        self.assertEqual(second.reservation_id, first.reservation_id)
        self.assertEqual(
            second.reservation_fencing_token,
            first.reservation_fencing_token,
        )
        self.assertEqual(second.updated_at, first.updated_at)

    def test_binding_different_reservation_generation_is_rejected(self):
        reservation, _ = self._reserve_and_bind()
        with self.assertRaisesRegex(ValueError, "job_reservation_binding_conflict"):
            self.jobs.bind_reservation(
                self.owner_id, self.job.job_id,
                reservation_id=reservation.reservation_id,
                fencing_token=reservation.fencing_token + 1,
            )

    def test_bound_job_requires_active_reservation_for_claim_and_completion(self):
        reservation, bound = self._reserve_and_bind()
        self.assertEqual(bound.reservation_id, reservation.reservation_id)
        claimed = self.jobs.claim_next(self.device.token)
        self.assertEqual(claimed.job_id, self.job.job_id)
        self.assertEqual(claimed.reservation_id, reservation.reservation_id)
        self.assertEqual(claimed.reservation_fencing_token, reservation.fencing_token)
        self.assertEqual(
            claimed.public_dict()["reservation_id"], reservation.reservation_id,
        )
        self.assertEqual(
            claimed.public_dict()["reservation_fencing_token"], reservation.fencing_token,
        )
        self.reservations.release(
            self.device.token, reservation.reservation_id,
            reservation.token, fencing_token=reservation.fencing_token,
        )
        with self.assertRaises(StaleReservation):
            self.jobs.complete_job(
                self.device.token, claimed.job_id,
                lease_token=claimed.lease_token, result_text="must not publish",
            )
        self.assertEqual(self.jobs.get_job(self.owner_id, claimed.job_id).status, "running")

    def test_worker_lease_renewal_also_extends_reservation_lease(self):
        from datetime import datetime
        reservation, _ = self._reserve_and_bind()
        claimed = self.jobs.claim_next(self.device.token)
        before = datetime.fromisoformat(reservation.expires_at)
        renewed = self.jobs.renew_job_lease(
            self.device.token, claimed.job_id, lease_token=claimed.lease_token,
        )
        with closing(sqlite3.connect(self.reservations.path)) as db, db:
            expiry = db.execute(
                "SELECT expires_at FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()[0]
        self.assertGreater(datetime.fromisoformat(expiry), before)
        self.assertEqual(renewed.lease_token, claimed.lease_token)

    def test_terminal_completion_journals_release_for_direct_job_binding(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=TestCipher(),
            reservation_service=self.reservations,
        )
        job = jobs.create_job(
            self.owner_id, model_id="local/model",
            device_id=self.device.device.device_id, input_text="terminal-release",
        )
        self._refresh_device_heartbeat()
        reservation = self.reservations.reserve(
            self.session.token, self.device.device.device_id, job.job_id,
            memory_bytes=100, cpu_millicores=100, gpu_memory_bytes=0,
            idempotency_key="terminal-release-reservation",
            reservation_secret="terminal-release-secret-with-entropy",
        )
        jobs.bind_reservation(
            self.owner_id, job.job_id, reservation_id=reservation.reservation_id,
            fencing_token=reservation.fencing_token,
        )
        claimed = jobs.claim_next(self.device.token)
        completed = jobs.complete_job(
            self.device.token, job.job_id,
            lease_token=claimed.lease_token, result_text="done",
        )
        self.assertEqual(completed.status, "succeeded")
        pending = [
            item for item in jobs.list_pending_reservation_operations()
            if item.job_id == job.job_id and item.operation_kind == "release"
        ]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].reservation_id, reservation.reservation_id)
        self.assertEqual(pending[0].fencing_token, reservation.fencing_token)
        self.assertIsNone(pending[0].reservation_secret)
        reconciled = jobs.reconcile_pending_reservation_releases(
            self.reservations, limit=10,
        )
        self.assertEqual(reconciled, {"processed": 1, "remaining": 0})
        with closing(sqlite3.connect(self.reservations.path)) as db, db:
            state = db.execute(
                "SELECT status FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()[0]
        self.assertEqual(state, "released")

    def test_failed_completion_also_journals_reservation_release(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=TestCipher(),
            reservation_service=self.reservations,
        )
        job = jobs.create_job(
            self.owner_id, model_id="local/model",
            device_id=self.device.device.device_id, input_text="terminal-failure",
        )
        self._refresh_device_heartbeat()
        reservation = self.reservations.reserve(
            self.session.token, self.device.device.device_id, job.job_id,
            memory_bytes=100, cpu_millicores=100, gpu_memory_bytes=0,
            idempotency_key="terminal-failure-reservation",
            reservation_secret="terminal-failure-secret-with-entropy",
        )
        jobs.bind_reservation(
            self.owner_id, job.job_id, reservation_id=reservation.reservation_id,
            fencing_token=reservation.fencing_token,
        )
        claimed = jobs.claim_next(self.device.token)
        completed = jobs.complete_job(
            self.device.token, job.job_id,
            lease_token=claimed.lease_token, error_code="provider_failed",
        )
        self.assertEqual(completed.status, "failed")
        pending = [
            item for item in jobs.list_pending_reservation_operations()
            if item.job_id == job.job_id and item.operation_kind == "release"
        ]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].reservation_id, reservation.reservation_id)

    def test_expired_worker_claim_journals_and_reconciles_reservation_release(self):
        # Pending reservation operations are encrypted at rest.  This test
        # exercises that journal contract, so its service must use a cipher.
        self.jobs = InferenceJobService(
            self.database, self.pairing, cipher=_ReservationJournalTestCipher(),
            reservation_service=self.reservations,
        )
        self.job = self.jobs.create_job(
            self.owner_id, model_id="local/model",
            device_id=self.device.device.device_id, input_text="expired-claim",
        )
        reservation, _ = self._reserve_and_bind()
        claimed = self.jobs.claim_next(self.device.token)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                ("2000-01-01T00:00:00+00:00", claimed.job_id),
            )
        self.assertIsNone(self.jobs.claim_next(self.device.token))
        failed = self.jobs.get_job(self.owner_id, claimed.job_id)
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.error_code, "lease_expired")
        pending = [
            item for item in self.jobs.list_pending_reservation_operations()
            if item.job_id == claimed.job_id and item.operation_kind == "release"
        ]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].reservation_id, reservation.reservation_id)
        reconciled = self.jobs.reconcile_pending_reservation_releases(
            self.reservations, limit=10,
        )
        self.assertEqual(reconciled, {"processed": 1, "remaining": 0})
        with closing(sqlite3.connect(self.reservations.path)) as db, db:
            ledger = db.execute(
                "SELECT status FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()
        self.assertEqual(ledger[0], "released")

    def test_reservation_revocation_fences_job_lease_renewal(self):
        reservation, _ = self._reserve_and_bind()
        claimed = self.jobs.claim_next(self.device.token)
        self.reservations.release(
            self.device.token, reservation.reservation_id,
            reservation.token, fencing_token=reservation.fencing_token,
        )
        with self.assertRaises(StaleReservation):
            self.jobs.renew_job_lease(
                self.device.token, claimed.job_id, lease_token=claimed.lease_token,
            )

    def test_reservation_binding_rejects_foreign_job_task(self):
        self._refresh_device_heartbeat()
        reservation = self.reservations.reserve(
            self.session.token, self.device.device.device_id, "f" * 32,
            memory_bytes=100, cpu_millicores=100, gpu_memory_bytes=0,
            idempotency_key="foreign-task",
            reservation_secret="foreign-reservation-secret-with-entropy",
        )
        with self.assertRaises(StaleReservation):
            self.jobs.bind_reservation(
                self.owner_id, self.job.job_id,
                reservation_id=reservation.reservation_id,
                fencing_token=reservation.fencing_token,
            )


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

    def test_preclaim_reserve_bind_and_renew_require_a_live_worker_claim(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=TestCipher(),
        )
        for operation_kind in ("reserve", "bind", "renew"):
            with self.subTest(operation_kind=operation_kind):
                with self.assertRaisesRegex(
                    ValueError, "reservation_operation_requires_live_job_claim",
                ):
                    jobs.begin_reservation_operation(
                        "owner", self.job.job_id,
                        device_id=self.device.device.device_id,
                        idempotency_key=f"preclaim-{operation_kind}",
                        operation_kind=operation_kind,
                        memory_bytes=1, cpu_millicores=1, gpu_memory_bytes=0,
                        reservation_secret="preclaim-secret-with-sufficient-entropy",
                    )

        with closing(sqlite3.connect(self.database)) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM inference_reservation_operations"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_queued_job_cannot_use_a_fabricated_worker_lease_for_reservation(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=TestCipher(),
        )
        with self.assertRaisesRegex(ValueError, "job_lease_expired_or_not_owned"):
            jobs.begin_reservation_operation(
                "owner", self.job.job_id,
                device_id=self.device.device.device_id,
                idempotency_key="fabricated-preclaim-lease",
                operation_kind="reserve",
                memory_bytes=1, cpu_millicores=1, gpu_memory_bytes=0,
                reservation_secret="preclaim-secret-with-sufficient-entropy",
                lease_token="a" * 40,
            )

        with closing(sqlite3.connect(self.database)) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM inference_reservation_operations"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_reservation_operation_journal_schema_stores_only_ciphertext_fields(self):
        with closing(sqlite3.connect(self.database)) as db:
            columns = {
                row[1] for row in db.execute(
                    "PRAGMA table_info(inference_reservation_operations)"
                )
            }

        self.assertIn("reservation_secret_ciphertext", columns)
        self.assertIn("completion_result_ciphertext", columns)
        self.assertIn("reservation_secret_key_id", columns)
        self.assertIn("completion_result_key_id", columns)
        self.assertNotIn("reservation_secret", columns)
        self.assertNotIn("result_text", columns)

    def test_legacy_plaintext_reservation_journal_fails_closed(self):
        database = Path(self.tmp.name) / "legacy-journal.sqlite"
        pairing = DevicePairingService(database)
        with closing(sqlite3.connect(database)) as db:
            db.execute(
                "CREATE TABLE inference_reservation_operations("
                "operation_id TEXT PRIMARY KEY, result_text TEXT)"
            )
            db.commit()

        with self.assertRaisesRegex(
            RuntimeError, "plaintext_reservation_operation_journal_requires_explicit_migration"
        ):
            InferenceJobService(database, pairing)

    def test_completion_rejects_unencodable_result_without_mutating_job(self):
        # This fixture enables reservation-bound claims. Use the same database
        # without reservation enforcement to isolate result validation.
        jobs = InferenceJobService(self.database, self.pairing)
        claimed = jobs.claim_next(self.device.token)
        self.assertIsNotNone(claimed)

        with self.assertRaisesRegex(ValueError, "invalid_result"):
            jobs.complete_job(
                self.device.token, claimed.job_id,
                lease_token=claimed.lease_token, result_text="invalid-" + chr(0xD800),
            )

        unchanged = jobs.get_job(self.owner_id, claimed.job_id)
        self.assertEqual(unchanged.status, "running")
        self.assertIsNone(unchanged.result_text)

        completed = jobs.complete_job(
            self.device.token, claimed.job_id,
            lease_token=claimed.lease_token, result_text="valid result",
        )
        self.assertEqual(completed.status, "succeeded")
        self.assertEqual(completed.result_text, "valid result")

    def _expire(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                ("2000-01-01T00:00:00+00:00", self.job.job_id),
            )
            db.commit()

    def test_expired_job_is_interrupted_and_never_automatically_replayed(self):
        first = self.jobs.claim_next(self.device.token)
        self.assertIsNotNone(first.lease_token)
        self._expire()

        # A subsequent poll must not reclaim uncertain in-flight work.
        self.assertIsNone(self.jobs.claim_next(self.device.token))
        interrupted = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(interrupted.status, "failed")
        self.assertEqual(interrupted.error_code, "lease_expired")
        self.assertIsNone(interrupted.lease_expires_at)
        self.assertIsNone(interrupted.lease_token)

        # The original worker is fenced after expiry and cannot publish late.
        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token=first.lease_token, result_text="late result",
            )
        persisted = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(persisted.status, "failed")
        self.assertIsNone(persisted.result_text)

    def test_expired_job_does_not_block_a_distinct_queued_job(self):
        first = self.jobs.claim_next(self.device.token)
        self._expire()
        replacement = self.jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="new attempt",
        )

        claimed = self.jobs.claim_next(self.device.token)

        self.assertEqual(claimed.job_id, replacement.job_id)
        self.assertNotEqual(claimed.job_id, first.job_id)
        self.assertEqual(
            self.jobs.get_job("owner", first.job_id).error_code,
            "lease_expired",
        )

    def test_injected_clock_deterministically_expires_lease(self):
        from datetime import datetime, timedelta, timezone

        class Clock:
            def __init__(self):
                self.value = datetime(2026, 12, 22, tzinfo=timezone.utc)

            def __call__(self):
                return self.value

        clock = Clock()
        jobs = InferenceJobService(
            self.database, self.pairing, lease_seconds=30, clock=clock
        )
        claimed = jobs.claim_next(self.device.token)
        clock.value += timedelta(seconds=31)

        self.assertIsNone(jobs.claim_next(self.device.token))
        expired = jobs.get_job("owner", self.job.job_id)
        self.assertEqual(expired.status, "failed")
        self.assertEqual(expired.error_code, "lease_expired")
        with self.assertRaisesRegex(ValueError, "lease_expired_or_not_owned"):
            jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token=claimed.lease_token, result_text="too late",
            )

    def test_live_claim_can_be_renewed_with_same_fencing_token(self):
        from datetime import datetime, timedelta, timezone

        class Clock:
            def __init__(self):
                self.value = datetime.now(timezone.utc)

            def __call__(self):
                return self.value

        clock = Clock()
        jobs = InferenceJobService(
            self.database, self.pairing, lease_seconds=30, clock=clock
        )
        claimed = jobs.claim_next(self.device.token)
        original_expiry = claimed.lease_expires_at
        clock.value += timedelta(seconds=1)

        renewed = jobs.renew_job_lease(
            self.device.token, claimed.job_id, lease_token=claimed.lease_token
        )
        self.assertEqual(renewed.lease_token, claimed.lease_token)
        self.assertGreater(renewed.lease_expires_at, original_expiry)

    def test_renewal_rejects_invalid_monotonic_deadlines(self):
        claimed = self.jobs.claim_next(self.device.token)
        invalid_deadlines = (
            True, float("nan"), float("inf"), float("-inf"),
            0, -1, "later", 1 << 10000,
        )
        for index, deadline in enumerate(invalid_deadlines):
            with self.subTest(case=index):
                with self.assertRaisesRegex(ValueError, "invalid_lease_renewal_deadline"):
                    self.jobs.renew_job_lease(
                        self.device.token,
                        claimed.job_id,
                        lease_token=claimed.lease_token,
                        deadline_monotonic=deadline,
                    )

    def test_renewal_waiting_on_database_lock_cannot_commit_after_deadline(self):
        import time

        claimed = self.jobs.claim_next(self.device.token)
        lock = sqlite3.connect(self.database, timeout=1)
        lock.execute("BEGIN IMMEDIATE")
        try:
            deadline = time.monotonic() + 0.05
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    self.jobs.renew_job_lease,
                    self.device.token,
                    claimed.job_id,
                    lease_token=claimed.lease_token,
                    deadline_monotonic=deadline,
                )
                time.sleep(0.1)
                lock.rollback()
                with self.assertRaisesRegex(
                    TimeoutError, "job_lease_renewal_deadline_exceeded"
                ):
                    future.result(timeout=2)
        finally:
            lock.close()

        # The delayed attempt must not extend the original lease.
        current = self.jobs.get_job("owner", claimed.job_id)
        self.assertEqual(current.lease_expires_at, claimed.lease_expires_at)

    def test_expired_claim_cannot_be_renewed_or_resurrected(self):
        from datetime import datetime, timedelta, timezone

        class Clock:
            def __init__(self):
                self.value = datetime.now(timezone.utc)

            def __call__(self):
                return self.value

        clock = Clock()
        jobs = InferenceJobService(
            self.database, self.pairing, lease_seconds=30, clock=clock
        )
        claimed = jobs.claim_next(self.device.token)
        clock.value += timedelta(seconds=31)

        with self.assertRaisesRegex(ValueError, "lease_expired_or_not_owned"):
            jobs.renew_job_lease(
                self.device.token, claimed.job_id, lease_token=claimed.lease_token
            )
        self.assertIsNone(jobs.claim_next(self.device.token))
        expired = jobs.get_job("owner", claimed.job_id)
        self.assertEqual(expired.status, "failed")
        self.assertEqual(expired.error_code, "lease_expired")

    def test_revoked_device_cannot_renew_claim(self):
        from datetime import datetime, timezone

        jobs = InferenceJobService(
            self.database, self.pairing, clock=lambda: datetime.now(timezone.utc)
        )
        claimed = jobs.claim_next(self.device.token)
        self.pairing.revoke_device("owner", self.device.device.device_id)
        with self.assertRaisesRegex(PermissionError, "invalid_device_credential"):
            jobs.renew_job_lease(
                self.device.token, claimed.job_id, lease_token=claimed.lease_token
            )

    def test_clock_must_remain_timezone_aware_after_initialization(self):
        from datetime import datetime, timezone

        class Clock:
            value = datetime(2026, 12, 22, tzinfo=timezone.utc)

            def __call__(self):
                return self.value

        clock = Clock()
        jobs = InferenceJobService(
            self.database, self.pairing, clock=clock
        )
        clock.value = datetime(2026, 12, 22)
        with self.assertRaisesRegex(ValueError, "clock_must_return_timezone_aware_datetime"):
            jobs.list_jobs("owner")

    def test_naive_injected_clock_is_rejected(self):
        from datetime import datetime

        with self.assertRaisesRegex(ValueError, "clock_must_return_timezone_aware_datetime"):
            InferenceJobService(
                self.database, self.pairing, clock=lambda: datetime(2026, 12, 22)
            )

    def test_cancel_rejects_invalid_owner_and_job_identifiers(self):
        for invalid_owner in (" " * 3, "owner-" + chr(0xD800), "x" * 129):
            with self.subTest(owner_length=len(invalid_owner)):
                with self.assertRaisesRegex(ValueError, "invalid_owner"):
                    self.jobs.cancel_job(invalid_owner, self.job.job_id)
        with self.assertRaisesRegex(ValueError, "invalid_job_id"):
            self.jobs.cancel_job("owner", "../not-a-job-id")
        self.assertEqual(
            self.jobs.get_job("owner", self.job.job_id).status, "queued"
        )

    def test_cancel_revokes_inflight_lease_token(self):
        claimed = self.jobs.claim_next(self.device.token)
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token=claimed.lease_token, result_text="late",
            )
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "cancelled")

    def test_cancel_atomically_journals_encrypted_release_for_known_reservation(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        claimed = jobs.claim_next(self.device.token)
        operation = jobs.begin_reservation_operation(
            "owner", claimed.job_id, device_id=self.device.device.device_id,
            idempotency_key="cancel-bound-reservation", operation_kind="reserve",
            memory_bytes=4096, cpu_millicores=500, gpu_memory_bytes=2048,
            lease_token=claimed.lease_token,
        )
        jobs.record_reservation_operation_outcome(
            "owner", operation.operation_id,
            lease_token=claimed.lease_token,
            reservation_id="00000000000000000000000000000021",
            fencing_token=17, reservation_secret="release-secret-value-with-entropy-123",
        )
        jobs.transition_reservation_operation(
            "owner", operation.operation_id, state="completed",
        )

        self.assertTrue(jobs.cancel_job("owner", claimed.job_id))
        self.assertFalse(jobs.cancel_job("owner", claimed.job_id))

        pending = [
            item for item in jobs.list_pending_reservation_operations()
            if item.job_id == claimed.job_id and item.operation_kind == "release"
        ]
        self.assertEqual(len(pending), 1)
        release = pending[0]
        self.assertEqual(release.reservation_id, "00000000000000000000000000000021")
        self.assertEqual(release.fencing_token, 17)
        self.assertEqual(release.reservation_secret, "release-secret-value-with-entropy-123")
        self.assertEqual(release.memory_bytes, 4096)
        self.assertNotIn("reservation_secret", release.public_dict())

        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT reservation_secret_ciphertext FROM inference_reservation_operations "
                "WHERE operation_id=?", (release.operation_id,),
            ).fetchone()
        self.assertNotIn(b"release-secret-value", row[0])
        self.assertEqual(
            jobs.get_job("owner", claimed.job_id).status, "cancelled"
        )

    def test_cancelled_job_reservation_release_is_reconciled_idempotently(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        claimed = jobs.claim_next(self.device.token)
        operation = jobs.begin_reservation_operation(
            "owner", claimed.job_id, device_id=self.device.device.device_id,
            idempotency_key="reconcile-cancelled-reservation",
            operation_kind="reserve", memory_bytes=128, cpu_millicores=250,
            gpu_memory_bytes=0, lease_token=claimed.lease_token,
        )
        jobs.record_reservation_operation_outcome(
            "owner", operation.operation_id, lease_token=claimed.lease_token,
            reservation_id="00000000000000000000000000000031",
            fencing_token=23, reservation_secret="reservation-secret-for-reconcile",
        )
        jobs.transition_reservation_operation(
            "owner", operation.operation_id, state="completed",
        )
        self.assertTrue(jobs.cancel_job("owner", claimed.job_id))

        class Ledger:
            def __init__(self):
                self.status = "active"
                self.calls = []

            def release_active_reservation(
                self, owner_id, device_id, task_id, reservation_id, fencing_token, callback
            ):
                self.calls.append((owner_id, device_id, task_id, reservation_id, fencing_token))
                return callback({
                    "owner_id": owner_id, "device_id": device_id, "task_id": task_id,
                    "reservation_id": reservation_id, "fencing_token": fencing_token,
                    "status": self.status,
                })

        ledger = Ledger()
        result = jobs.reconcile_pending_reservation_releases(ledger)
        self.assertEqual(result, {"processed": 1, "remaining": 0})
        self.assertEqual(
            ledger.calls,
            [("owner", self.device.device.device_id, claimed.job_id,
              "00000000000000000000000000000031", 23)],
        )
        pending = [
            item for item in jobs.list_pending_reservation_operations()
            if item.operation_kind == "release"
        ]
        self.assertEqual(pending, [])
        self.assertEqual(
            jobs.get_reservation_operation("owner", operation.operation_id).state,
            "completed",
        )

    def test_release_reconciler_rejects_invalid_ledger_identity_without_acknowledging(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        claimed = jobs.claim_next(self.device.token)
        operation = jobs.begin_reservation_operation(
            "owner", claimed.job_id, device_id=self.device.device.device_id,
            idempotency_key="reconcile-invalid-ledger-identity",
            operation_kind="reserve", lease_token=claimed.lease_token,
        )
        jobs.record_reservation_operation_outcome(
            "owner", operation.operation_id, lease_token=claimed.lease_token,
            reservation_id="00000000000000000000000000000032",
            fencing_token=24, reservation_secret="reservation-secret-for-reconcile",
        )
        jobs.transition_reservation_operation("owner", operation.operation_id, state="completed")
        jobs.cancel_job("owner", claimed.job_id)

        class WrongLedger:
            def release_active_reservation(self, owner_id, device_id, task_id,
                                           reservation_id, fencing_token, callback):
                return callback({
                    "owner_id": owner_id, "device_id": device_id, "task_id": "wrong-task",
                    "reservation_id": reservation_id, "fencing_token": fencing_token,
                    "status": "active",
                })

        with self.assertRaisesRegex(RuntimeError, "reservation_release_ledger_identity_mismatch"):
            jobs.reconcile_pending_reservation_releases(WrongLedger())
        release = next(
            item for item in jobs.list_pending_reservation_operations()
            if item.operation_kind == "release"
        )
        self.assertEqual(release.state, "pending")

    def test_wrong_lease_token_cannot_complete_job(self):
        claimed = self.jobs.claim_next(self.device.token)
        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token="z" * 43, result_text="forged",
            )
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "running")

    def test_completion_rejects_a_suppressed_database_transition(self):
        claimed = self.jobs.claim_next(self.device.token)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                """CREATE TRIGGER suppress_inference_job_completion
                   BEFORE UPDATE OF status ON inference_jobs
                   WHEN NEW.status IN ('succeeded', 'failed')
                   BEGIN SELECT RAISE(IGNORE); END"""
            )
            db.commit()

        with self.assertRaisesRegex(ValueError, "job_completion_transition_rejected"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token=claimed.lease_token, result_text="must not be acknowledged",
            )

        persisted = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(persisted.status, "running")
        self.assertIsNone(persisted.result_text)
        self.assertIsNone(persisted.lease_token)


    def test_job_repr_redacts_prompt_and_result_payloads(self):
        claimed = self.jobs.claim_next(self.device.token)
        completed = self.jobs.complete_job(
            self.device.token,
            self.job.job_id,
            lease_token=claimed.lease_token,
            result_text="private inference result",
        )

        representation = repr(completed)
        self.assertNotIn("hello", representation)
        self.assertNotIn("private inference result", representation)
        self.assertIn(self.job.job_id, representation)
        self.assertEqual(completed.input_text, "hello")
        self.assertEqual(completed.result_text, "private inference result")


    def test_concurrent_workers_cannot_claim_the_same_job(self):
        barrier = Barrier(2)

        def claim():
            barrier.wait(timeout=2)
            return self.jobs.claim_next(self.device.token)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim) for _ in range(2)]
            results = [future.result(timeout=5) for future in futures]

        claimed = [item for item in results if item is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0].job_id, self.job.job_id)
        self.assertTrue(claimed[0].lease_token)
        self.assertEqual(sum(item is None for item in results), 1)

    def test_expired_job_can_be_retried_as_a_new_auditable_job(self):
        first = self.jobs.claim_next(self.device.token)
        self._expire()
        self.assertIsNone(self.jobs.claim_next(self.device.token))

        original = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(original.status, "failed")
        self.assertEqual(original.error_code, "lease_expired")

        retry = self.jobs.retry_job("owner", self.job.job_id)

        self.assertNotEqual(retry.job_id, self.job.job_id)
        self.assertEqual(retry.retry_of_job_id, self.job.job_id)
        self.assertEqual(retry.status, "queued")
        self.assertEqual(retry.input_text, "hello")
        self.assertIsNone(retry.result_text)
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "failed")
        claimed_retry = self.jobs.claim_next(self.device.token)
        self.assertEqual(claimed_retry.job_id, retry.job_id)
        self.assertNotEqual(claimed_retry.lease_token, first.lease_token)

    def test_encrypted_retry_rebinds_payload_to_new_job_identity(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(self.database, self.pairing, cipher=TestCipher())
        first = jobs.claim_next(self.device.token)
        self._expire()
        self.assertIsNone(jobs.claim_next(self.device.token))

        retry = jobs.retry_job("owner", self.job.job_id)
        self.assertEqual(retry.input_text, "hello")
        self.assertEqual(retry.retry_of_job_id, self.job.job_id)
        with closing(sqlite3.connect(self.database)) as db:
            original_ciphertext = db.execute(
                "SELECT input_ciphertext FROM inference_jobs WHERE job_id=?",
                (self.job.job_id,),
            ).fetchone()[0]
            retry_ciphertext = db.execute(
                "SELECT input_ciphertext FROM inference_jobs WHERE job_id=?",
                (retry.job_id,),
            ).fetchone()[0]
        self.assertNotEqual(original_ciphertext, retry_ciphertext)
        self.assertNotEqual(first.job_id, retry.job_id)

    def test_retry_requires_owner_scope_and_terminal_failure(self):
        with self.assertRaisesRegex(LookupError, "job_not_found"):
            self.jobs.retry_job("another-owner", self.job.job_id)
        with self.assertRaisesRegex(ValueError, "only_failed_jobs"):
            self.jobs.retry_job("owner", self.job.job_id)

    def test_public_dict_redacts_prompt_and_result_payloads(self):
        claimed = self.jobs.claim_next(self.device.token)
        completed = self.jobs.complete_job(
            self.device.token,
            self.job.job_id,
            lease_token=claimed.lease_token,
            result_text="private inference result",
        )

        public = completed.public_dict()
        self.assertEqual(set(public), {
            "job_id", "owner_id", "model_id", "device_id", "status",
            "error_code", "created_at", "updated_at", "lease_expires_at",
            "reservation_id", "reservation_fencing_token", "retry_of_job_id",
        })
        self.assertIsNone(public["reservation_id"])
        self.assertIsNone(public["reservation_fencing_token"])
        self.assertNotIn("input_text", public)
        self.assertNotIn("result_text", public)
        self.assertNotIn("lease_token", public)
        self.assertNotIn("private inference result", repr(public))
        self.assertEqual(completed.input_text, "hello")
        self.assertEqual(completed.result_text, "private inference result")


    def test_encrypted_input_and_result_use_cipher_columns_not_legacy_text_columns(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(self.database, self.pairing, cipher=TestCipher())
        claimed = jobs.claim_next(self.device.token)
        completed = jobs.complete_job(
            self.device.token,
            self.job.job_id,
            lease_token=claimed.lease_token,
            result_text="private result payload",
        )

        self.assertEqual(completed.input_text, "hello")
        self.assertEqual(completed.result_text, "private result payload")
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT input_text, input_key_id, input_ciphertext, "
                "result_text, result_key_id, result_ciphertext "
                "FROM inference_jobs WHERE job_id=?",
                (self.job.job_id,),
            ).fetchone()

        self.assertEqual(row[0], "")
        self.assertTrue(row[1])
        self.assertTrue(row[2])
        self.assertIsNone(row[3])
        self.assertTrue(row[4])
        self.assertTrue(row[5])

    def test_encrypted_result_rejects_ciphertext_from_another_field(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(self.database, self.pairing, cipher=TestCipher())
        claimed = jobs.claim_next(self.device.token)
        jobs.complete_job(
            self.device.token,
            self.job.job_id,
            lease_token=claimed.lease_token,
            result_text="private result payload",
        )
        with closing(sqlite3.connect(self.database)) as db:
            input_ciphertext = db.execute(
                "SELECT input_ciphertext FROM inference_jobs WHERE job_id=?",
                (self.job.job_id,),
            ).fetchone()[0]
            db.execute(
                "UPDATE inference_jobs SET result_ciphertext=? WHERE job_id=?",
                (input_ciphertext, self.job.job_id),
            )
            db.commit()

        with self.assertRaisesRegex(ValueError, "associated_data_mismatch"):
            jobs.get_job("owner", self.job.job_id)


    def test_partial_encrypted_input_metadata_fails_closed(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(self.database, self.pairing, cipher=TestCipher())
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET input_text='', input_key_id=NULL, input_ciphertext=? WHERE job_id=?",
                (b"incomplete-ciphertext", self.job.job_id),
            )
            db.commit()

        with self.assertRaisesRegex(ValueError, "inference_input_storage_inconsistent"):
            jobs.get_job("owner", self.job.job_id)

    def test_encrypted_result_rejects_legacy_plaintext_residue(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(self.database, self.pairing, cipher=TestCipher())
        claimed = jobs.claim_next(self.device.token)
        jobs.complete_job(
            self.device.token,
            self.job.job_id,
            lease_token=claimed.lease_token,
            result_text="private result payload",
        )
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET result_text=? WHERE job_id=?",
                ("plaintext residue", self.job.job_id),
            )
            db.commit()

        with self.assertRaisesRegex(ValueError, "inference_result_storage_inconsistent"):
            jobs.get_job("owner", self.job.job_id)


    def test_encrypted_service_rejects_plaintext_input_after_cipher_metadata_removed(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(self.database, self.pairing, cipher=TestCipher())
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET input_key_id=NULL, input_ciphertext=NULL, "
                "input_text=? WHERE job_id=?",
                ("tampered plaintext", self.job.job_id),
            )
            db.commit()

        with self.assertRaisesRegex(RuntimeError, "inference_input_storage_inconsistent"):
            jobs.get_job("owner", self.job.job_id)

    def test_encrypted_service_rejects_plaintext_result_after_cipher_metadata_removed(self):
        TestCipher = _ReservationJournalTestCipher
        jobs = InferenceJobService(self.database, self.pairing, cipher=TestCipher())
        claimed = jobs.claim_next(self.device.token)
        jobs.complete_job(
            self.device.token,
            self.job.job_id,
            lease_token=claimed.lease_token,
            result_text="private result payload",
        )
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET result_key_id=NULL, result_ciphertext=NULL, "
                "result_text=? WHERE job_id=?",
                ("tampered plaintext", self.job.job_id),
            )
            db.commit()

        with self.assertRaisesRegex(RuntimeError, "inference_result_storage_inconsistent"):
            jobs.get_job("owner", self.job.job_id)


    def test_cancellation_fails_closed_while_provider_reservation_outcome_is_unknown(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(
            jobs, "owner", self.job.job_id,
            device_id=self.device.device.device_id,
            idempotency_key="cancel-with-unknown-provider-outcome",
            operation_kind="reserve",
        )
        claimed = self._reservation_claims[id(jobs)]

        # The provider may have allocated capacity, but its identity has not
        # been durably recorded. Cancelling must not release an older/no
        # reservation and must not revoke the live job claim.
        with self.assertRaisesRegex(
            RuntimeError, "cancel_blocked_by_unresolved_reservation_operation"
        ):
            jobs.cancel_job("owner", claimed.job_id)

        persisted = jobs.get_job("owner", claimed.job_id)
        self.assertEqual(persisted.status, "running")
        renewed = jobs.renew_job_lease(
            self.device.token, claimed.job_id, lease_token=claimed.lease_token,
        )
        self.assertEqual(renewed.lease_token, claimed.lease_token)
        unresolved = jobs.get_reservation_operation("owner", operation.operation_id)
        self.assertEqual(unresolved.state, "pending")
        self.assertIsNone(unresolved.reservation_id)
        self.assertIsNone(unresolved.fencing_token)

    def test_cancellation_and_completion_race_has_one_terminal_winner(self):
        claimed = self.jobs.claim_next(self.device.token)
        barrier = Barrier(2)

        def cancel():
            barrier.wait(timeout=2)
            return self.jobs.cancel_job("owner", self.job.job_id)

        def complete():
            barrier.wait(timeout=2)
            try:
                return self.jobs.complete_job(
                    self.device.token,
                    self.job.job_id,
                    lease_token=claimed.lease_token,
                    result_text="race result",
                )
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            cancel_future = pool.submit(cancel)
            complete_future = pool.submit(complete)
            cancelled = cancel_future.result(timeout=5)
            completed = complete_future.result(timeout=5)

        persisted = self.jobs.get_job("owner", self.job.job_id)
        self.assertIn(persisted.status, {"cancelled", "succeeded"})
        self.assertIsNone(persisted.lease_expires_at)
        self.assertIsNone(persisted.lease_token)
        if persisted.status == "cancelled":
            self.assertTrue(cancelled)
            self.assertIsNone(completed)
            self.assertIsNone(persisted.result_text)
        else:
            self.assertFalse(cancelled)
            self.assertIsNotNone(completed)
            self.assertEqual(persisted.result_text, "race result")

    def test_cancellation_racing_with_lease_renewal_cannot_resurrect_claim(self):
        claimed = self.jobs.claim_next(self.device.token)
        barrier = Barrier(2)

        def cancel():
            barrier.wait(timeout=2)
            return self.jobs.cancel_job("owner", self.job.job_id)

        def renew():
            barrier.wait(timeout=2)
            try:
                return self.jobs.renew_job_lease(
                    self.device.token,
                    self.job.job_id,
                    lease_token=claimed.lease_token,
                )
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            cancel_future = pool.submit(cancel)
            renew_future = pool.submit(renew)
            self.assertTrue(cancel_future.result(timeout=5))
            renewed = renew_future.result(timeout=5)

        persisted = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(persisted.status, "cancelled")
        self.assertIsNone(persisted.lease_expires_at)
        self.assertIsNone(persisted.lease_token)
        if renewed is not None:
            self.assertEqual(renewed.lease_token, claimed.lease_token)
            self.assertNotEqual(renewed.status, "cancelled")


    def _reservation_test_cipher(self):
        return _ReservationJournalTestCipher()


    def _begin_reservation_operation(self, jobs, owner_id, job_id, **kwargs):
        """Create provider-facing reservation intents only under a live claim."""
        if kwargs.get("operation_kind") in {"reserve", "bind", "renew"}:
            if kwargs.get("lease_token") is None:
                claims = getattr(self, "_reservation_claims", {})
                claimed = claims.get(id(jobs))
                if claimed is None:
                    claimed = jobs.claim_next(self.device.token)
                    self.assertIsNotNone(claimed)
                    claims[id(jobs)] = claimed
                    self._reservation_claims = claims
                job_id = claimed.job_id
                kwargs["lease_token"] = claimed.lease_token
        device_id = kwargs.pop("device_id", self.device.device.device_id)
        self.assertEqual(device_id, self.device.device.device_id)
        return jobs.begin_reservation_operation(
            owner_id, job_id, device_id=device_id, **kwargs
        )

    def test_reservation_journal_rejects_lone_surrogates_as_validation_errors(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        invalid_text = "\ud800"
        cases = (
            (
                "reserve",
                {"reservation_secret": invalid_text},
                "invalid_reservation_secret",
            ),
            (
                "complete",
                {"completion_result": invalid_text},
                "invalid_completion_result",
            ),
        )
        for operation_kind, extra, expected in cases:
            with self.subTest(operation_kind=operation_kind):
                with self.assertRaisesRegex(ValueError, expected):
                    jobs.begin_reservation_operation(
                        "owner", self.job.job_id,
                        device_id=self.device.device.device_id,
                        idempotency_key="invalid-unicode-" + operation_kind,
                        operation_kind=operation_kind,
                        **extra,
                    )

        with self.assertRaisesRegex(ValueError, "invalid_completion_result"):
            jobs.transition_reservation_operation(
                "owner", "0" * 32, state="completed",
                completion_result=invalid_text,
            )

        with self.assertRaisesRegex(ValueError, "invalid_owner"):
            jobs.begin_reservation_operation(
                "owner-" + chr(0xD800), self.job.job_id,
                device_id=self.device.device.device_id,
                idempotency_key="valid-owner-key", operation_kind="complete",
            )

        with self.assertRaisesRegex(ValueError, "invalid_idempotency_key"):
            jobs.begin_reservation_operation(
                "owner", self.job.job_id,
                device_id=self.device.device.device_id,
                idempotency_key="invalid-" + chr(0xD800), operation_kind="complete",
            )

    def test_provider_reservation_intents_require_a_live_job_claim(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        with self.assertRaisesRegex(
            ValueError, "reservation_operation_requires_live_job_claim"
        ):
            jobs.begin_reservation_operation(
                "owner", self.job.job_id, device_id=self.device.device.device_id,
                idempotency_key="unclaimed-reserve", operation_kind="reserve",
            )
        self.assertEqual(jobs.list_pending_reservation_operations(), [])

    def test_claim_bound_reservation_intent_rejects_expired_claim_at_creation(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        claimed = jobs.claim_next(self.device.token)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                ("2000-01-01T00:00:00+00:00", claimed.job_id),
            )
            db.commit()
        with self.assertRaisesRegex(ValueError, "job_lease_expired_or_not_owned"):
            jobs.begin_reservation_operation(
                "owner", claimed.job_id, device_id=self.device.device.device_id,
                idempotency_key="claim-bound-expired-at-start", operation_kind="reserve",
                lease_token=claimed.lease_token,
            )

    def test_claim_bound_reservation_intent_never_exposes_lease_hash(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        claimed = jobs.claim_next(self.device.token)
        operation = self._begin_reservation_operation(jobs,
            "owner", claimed.job_id, device_id=self.device.device.device_id,
            idempotency_key="claim-bound-redaction", operation_kind="reserve",
            lease_token=claimed.lease_token,
        )
        self.assertNotIn(operation.lease_token_hash, repr(operation))
        self.assertNotIn("lease_token_hash", operation.public_dict())
        self.assertNotIn(operation.lease_token_hash, str(operation.public_dict()))

    def test_claim_bound_reservation_operation_rejects_expired_job_lease(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        claimed = jobs.claim_next(self.device.token)
        operation = self._begin_reservation_operation(jobs,
            "owner", claimed.job_id, device_id=self.device.device.device_id,
            idempotency_key="claim-bound-reserve", operation_kind="reserve",
            lease_token=claimed.lease_token,
        )
        self._reservation_claims = {id(jobs): claimed}
        self.assertIsNotNone(operation.lease_token_hash)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                ("2000-01-01T00:00:00+00:00", claimed.job_id),
            )
            db.commit()
        # Expire the execution claim through the normal worker-recovery path.
        self.assertIsNone(jobs.claim_next(self.device.token))
        self.assertEqual(jobs.get_job("owner", claimed.job_id).status, "failed")
        recorded = jobs.record_reservation_operation_outcome(
            "owner", operation.operation_id,
            lease_token=self._reservation_claims[id(jobs)].lease_token,
                reservation_id="0000000000000000000000000000000e", fencing_token=1,
        )
        self.assertEqual(recorded.reservation_id, "0000000000000000000000000000000e")
        self.assertEqual(recorded.state, "pending")

        # A terminal acknowledgement cannot replace the provider identity.
        with self.assertRaisesRegex(ValueError, "reservation_operation_provider_outcome_conflict"):
            jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="completed",
                reservation_id="0000000000000000000000000000000f", fencing_token=1,
            )

        # Persisting a late provider fact does not revive the job claim, but
        # the journal may acknowledge this exact fenced outcome for recovery.
        completed = jobs.transition_reservation_operation(
            "owner", operation.operation_id, state="completed",
            reservation_id="0000000000000000000000000000000e", fencing_token=1,
        )
        self.assertEqual(completed.state, "completed")
        self.assertEqual(completed.fencing_token, 1)
        self.assertEqual(jobs.get_job("owner", claimed.job_id).status, "failed")
        with self.assertRaisesRegex(ValueError, "not_owned"):
            jobs.complete_job(
                self.device.token, claimed.job_id,
                lease_token=claimed.lease_token, result_text="stale worker result",
            )
        self.assertIsNone(jobs.get_job("owner", claimed.job_id).result_text)

    def test_claim_bound_reservation_operation_rejects_superseded_claim(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        claimed = jobs.claim_next(self.device.token)
        operation = self._begin_reservation_operation(jobs,
            "owner", claimed.job_id, device_id=self.device.device.device_id,
            idempotency_key="claim-bound-reserve-2", operation_kind="reserve",
            lease_token=claimed.lease_token,
        )
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET lease_token_hash=? WHERE job_id=?",
                ("0" * 64, claimed.job_id),
            )
            db.commit()
        with self.assertRaisesRegex(ValueError, "job_lease_expired_or_not_owned"):
            jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="abandoned"
            )

    def test_reservation_operation_intent_is_encrypted_and_idempotent(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-job-1", operation_kind="reserve",
            memory_bytes=1024, cpu_millicores=250, reservation_secret="secret-value",
        )
        replay = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-job-1", operation_kind="reserve",
            memory_bytes=1024, cpu_millicores=250, reservation_secret="secret-value",
        )
        self.assertEqual(replay.operation_id, operation.operation_id)
        self.assertEqual(replay.reservation_secret, "secret-value")
        self.assertEqual(operation.state, "pending")
        self.assertNotIn("secret-value", repr(operation))
        self.assertNotIn("reservation_secret", operation.public_dict())
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT reservation_secret_key_id,reservation_secret_ciphertext "
                "FROM inference_reservation_operations WHERE operation_id=?",
                (operation.operation_id,),
            ).fetchone()
        self.assertEqual(row[0], "test-aesgcm-v1")
        self.assertNotIn(b"secret-value", row[1])

    def test_reservation_operation_idempotency_conflict_is_rejected(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-job-2", operation_kind="reserve",
            memory_bytes=1024, reservation_secret="first-secret",
        )
        with self.assertRaisesRegex(ValueError, "reservation_operation_idempotency_conflict"):
            self._begin_reservation_operation(jobs,
                "owner", self.job.job_id, device_id=self.device.device.device_id,
                idempotency_key="reserve-job-2", operation_kind="reserve",
                memory_bytes=2048, reservation_secret="first-secret",
            )

    def test_reservation_operation_ciphertext_is_bound_to_operation_identity(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        first = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-job-3", operation_kind="reserve",
            reservation_secret="secret-one",
        )
        second = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-job-4", operation_kind="reserve",
            reservation_secret="secret-two",
        )
        with closing(sqlite3.connect(self.database)) as db:
            first_cipher = db.execute(
                "SELECT reservation_secret_ciphertext FROM inference_reservation_operations "
                "WHERE operation_id=?", (first.operation_id,)
            ).fetchone()[0]
            db.execute(
                "UPDATE inference_reservation_operations SET reservation_secret_ciphertext=? "
                "WHERE operation_id=?", (first_cipher, second.operation_id)
            )
            db.commit()
        with self.assertRaisesRegex(ValueError, "associated_data_mismatch"):
            jobs.get_reservation_operation("owner", second.operation_id)

    def test_reservation_operation_missing_key_fails_closed(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-job-5", operation_kind="reserve",
            reservation_secret="secret-value",
        )
        without_cipher = InferenceJobService(self.database, self.pairing)
        with self.assertRaisesRegex(RuntimeError, "inference_payload_cipher_required"):
            without_cipher.get_reservation_operation("owner", operation.operation_id)

    def test_pending_reservation_operation_recovery_scan_is_bounded(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        for index in range(3):
            self._begin_reservation_operation(jobs,
                "owner", self.job.job_id, device_id=self.device.device.device_id,
                idempotency_key=f"reserve-job-{index + 10}", operation_kind="reserve",
            )
        self.assertEqual(len(jobs.list_pending_reservation_operations(limit=2)), 2)
        with self.assertRaisesRegex(ValueError, "invalid_limit"):
            jobs.list_pending_reservation_operations(limit=101)

    def test_completion_result_is_encrypted_and_redacted_in_operation_journal(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="complete-job-result", operation_kind="complete",
            completion_result="private completion payload", target_status="succeeded",
        )
        self.assertEqual(operation.completion_result, "private completion payload")
        self.assertNotIn("private completion payload", repr(operation))
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT completion_result_key_id,completion_result_ciphertext "
                "FROM inference_reservation_operations WHERE operation_id=?",
                (operation.operation_id,),
            ).fetchone()
        self.assertEqual(row[0], "test-aesgcm-v1")
        self.assertNotIn(b"private completion payload", row[1])

    def test_reservation_secret_and_completion_result_cannot_swap_ciphertext_fields(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="both-sensitive-fields", operation_kind="complete",
            reservation_secret="secret-field", completion_result="result-field",
        )
        with closing(sqlite3.connect(self.database)) as db:
            secret_cipher = db.execute(
                "SELECT reservation_secret_ciphertext FROM inference_reservation_operations "
                "WHERE operation_id=?", (operation.operation_id,)
            ).fetchone()[0]
            db.execute(
                "UPDATE inference_reservation_operations SET completion_result_ciphertext=? "
                "WHERE operation_id=?", (secret_cipher, operation.operation_id)
            )
            db.commit()
        with self.assertRaisesRegex(ValueError, "associated_data_mismatch"):
            jobs.get_reservation_operation("owner", operation.operation_id)

    def test_reservation_operation_terminal_transition_is_idempotent_and_fenced(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-transition", operation_kind="reserve",
        )
        completed = jobs.transition_reservation_operation(
            "owner", operation.operation_id, state="completed",
            reservation_id="00000000000000000000000000000001", fencing_token=7,
            completion_result="provider receipt",
        )
        replay = jobs.transition_reservation_operation(
            "owner", operation.operation_id, state="completed",
            reservation_id="00000000000000000000000000000001", fencing_token=7,
            completion_result="provider receipt",
        )
        self.assertEqual(completed.state, "completed")
        self.assertEqual(completed.fencing_token, 7)
        self.assertEqual(replay.operation_id, operation.operation_id)
        self.assertEqual(replay.completion_result, "provider receipt")
        self.assertNotIn("provider receipt", repr(completed))
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT completion_result_key_id,completion_result_ciphertext "
                "FROM inference_reservation_operations WHERE operation_id=?",
                (operation.operation_id,),
            ).fetchone()
        self.assertEqual(row[0], "test-aesgcm-v1")
        self.assertNotIn(b"provider receipt", row[1])

    def test_provider_reservation_outcome_requires_original_job_claim_credential(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(
            jobs, "owner", self.job.job_id,
            device_id=self.device.device.device_id,
            idempotency_key="provider-outcome-requires-claim",
            operation_kind="reserve",
        )
        with self.assertRaisesRegex(PermissionError, "reservation_provider_outcome_not_authorized"):
            jobs.record_reservation_operation_outcome(
                "owner", operation.operation_id,
                lease_token="A" * 43,
                reservation_id="00000000000000000000000000000009",
                fencing_token=19,
            )
        with self.assertRaisesRegex(ValueError, "invalid_lease_token"):
            jobs.record_reservation_operation_outcome(
                "owner", operation.operation_id,
                lease_token="invalid",
                reservation_id="00000000000000000000000000000009",
                fencing_token=19,
            )

    def test_provider_reservation_outcome_is_durable_while_operation_pending(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="persist-provider-outcome", operation_kind="reserve",
        )
        recorded = jobs.record_reservation_operation_outcome(
            "owner", operation.operation_id, lease_token=self._reservation_claims[id(jobs)].lease_token,
                reservation_id="00000000000000000000000000000002",
            fencing_token=11, reservation_secret="provider-reservation-secret-0123456789abcdef",
        )
        replay = jobs.record_reservation_operation_outcome(
            "owner", operation.operation_id, lease_token=self._reservation_claims[id(jobs)].lease_token,
                reservation_id="00000000000000000000000000000002",
            fencing_token=11, reservation_secret="provider-reservation-secret-0123456789abcdef",
        )
        self.assertEqual(recorded.state, "pending")
        self.assertEqual(recorded.reservation_id, "00000000000000000000000000000002")
        self.assertEqual(recorded.fencing_token, 11)
        self.assertEqual(replay.reservation_secret, "provider-reservation-secret-0123456789abcdef")
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT reservation_secret_key_id,reservation_secret_ciphertext "
                "FROM inference_reservation_operations WHERE operation_id=?",
                (operation.operation_id,),
            ).fetchone()
        self.assertEqual(row[0], "test-aesgcm-v1")
        self.assertNotIn("provider-reservation-secret-0123456789abcdef".encode("utf-8"), row[1])
        with self.assertRaisesRegex(
            ValueError, "abandoned_reservation_operation_cannot_bind_outcome"
        ):
            jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="abandoned"
            )

    def test_provider_reservation_outcome_requires_canonical_reservation_id(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="canonical-reservation-id", operation_kind="reserve",
        )
        with self.assertRaisesRegex(ValueError, "invalid_reservation_id"):
            jobs.record_reservation_operation_outcome(
                "owner", operation.operation_id,
                lease_token="a" * 43,
                reservation_id="not-a-ledger-reservation-id", fencing_token=1,
            )
        with self.assertRaisesRegex(ValueError, "invalid_reservation_id"):
            jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="completed",
                reservation_id="not-a-ledger-reservation-id", fencing_token=1,
            )

    def test_provider_reservation_outcome_rejects_conflicting_replay(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="conflicting-provider-outcome", operation_kind="reserve",
        )
        jobs.record_reservation_operation_outcome(
            "owner", operation.operation_id, lease_token=self._reservation_claims[id(jobs)].lease_token,
                reservation_id="00000000000000000000000000000003",
            fencing_token=12,
        )
        with self.assertRaisesRegex(
            ValueError, "reservation_operation_provider_outcome_conflict"
        ):
            jobs.record_reservation_operation_outcome(
                "owner", operation.operation_id, lease_token=self._reservation_claims[id(jobs)].lease_token,
                reservation_id="00000000000000000000000000000004",
                fencing_token=13,
            )

    def test_provider_reservation_outcome_rejects_conflicting_secret_replay(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="conflicting-provider-secret", operation_kind="reserve",
        )
        jobs.record_reservation_operation_outcome(
            "owner", operation.operation_id, lease_token=self._reservation_claims[id(jobs)].lease_token,
                reservation_id="00000000000000000000000000000005",
            fencing_token=14, reservation_secret="first-reservation-secret-0123456789",
        )
        with self.assertRaisesRegex(
            ValueError, "reservation_operation_provider_secret_conflict"
        ):
            jobs.record_reservation_operation_outcome(
                "owner", operation.operation_id, lease_token=self._reservation_claims[id(jobs)].lease_token,
                reservation_id="00000000000000000000000000000005",
                fencing_token=14, reservation_secret="other-reservation-secret-0123456789",
            )

    def test_provider_reservation_outcome_is_owner_scoped(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="owner-scoped-provider-outcome", operation_kind="reserve",
        )
        with self.assertRaisesRegex(LookupError, "reservation_operation_not_found"):
            jobs.record_reservation_operation_outcome(
                "another-owner", operation.operation_id,
                lease_token=self._reservation_claims[id(jobs)].lease_token,
                reservation_id="00000000000000000000000000000006", fencing_token=15,
            )

    def test_provider_reservation_outcome_rejects_non_reservation_operation_kind(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="non-reservation-provider-outcome", operation_kind="complete",
        )
        with self.assertRaisesRegex(
            ValueError, "reservation_operation_kind_cannot_bind_provider_reservation"
        ):
            jobs.record_reservation_operation_outcome(
                "owner", operation.operation_id,
                lease_token="a" * 43,
                reservation_id="0000000000000000000000000000000f", fencing_token=16,
            )

    def test_provider_reservation_outcome_rejects_terminal_operation(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="terminal-provider-outcome", operation_kind="reserve",
        )
        jobs.transition_reservation_operation(
            "owner", operation.operation_id, state="completed",
            reservation_id="00000000000000000000000000000007", fencing_token=17,
        )
        with self.assertRaisesRegex(
            ValueError, "reservation_operation_state_conflict"
        ):
            jobs.record_reservation_operation_outcome(
                "owner", operation.operation_id,
                lease_token=self._reservation_claims[id(jobs)].lease_token,
                reservation_id="00000000000000000000000000000007", fencing_token=17,
            )

    def test_abandoned_reservation_operation_cannot_record_provider_outcome(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="abandon-with-provider-outcome", operation_kind="reserve",
        )
        with self.assertRaisesRegex(
            ValueError, "abandoned_reservation_operation_cannot_bind_outcome"
        ):
            jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="abandoned",
                reservation_id="00000000000000000000000000000008", fencing_token=9,
            )
        self.assertEqual(
            jobs.get_reservation_operation("owner", operation.operation_id).state,
            "pending",
        )
        abandoned = jobs.transition_reservation_operation(
            "owner", operation.operation_id, state="abandoned",
            error_code="provider_confirmed_absent",
        )
        self.assertEqual(abandoned.state, "abandoned")
        self.assertIsNone(abandoned.reservation_id)
        self.assertIsNone(abandoned.fencing_token)

    def test_reservation_operation_rejects_unfenced_reserve_completion(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-needs-fence", operation_kind="reserve",
        )
        with self.assertRaisesRegex(ValueError, "reservation_operation_requires_fenced_reservation"):
            jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="completed"
            )
        self.assertEqual(
            jobs.get_reservation_operation("owner", operation.operation_id).state,
            "pending",
        )

    def test_reservation_operation_rejects_conflicting_terminal_replay(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-terminal-conflict", operation_kind="reserve",
        )
        jobs.transition_reservation_operation(
            "owner", operation.operation_id, state="completed",
            reservation_id="00000000000000000000000000000009", fencing_token=3,
        )
        with self.assertRaisesRegex(ValueError, "reservation_operation_terminal_conflict"):
            jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="completed",
                reservation_id="0000000000000000000000000000000a", fencing_token=3,
            )

    def test_reservation_operation_stale_state_and_wrong_owner_are_rejected(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-stale-state", operation_kind="cancel",
        )
        with self.assertRaisesRegex(LookupError, "reservation_operation_not_found"):
            jobs.transition_reservation_operation(
                "other-owner", operation.operation_id, state="abandoned"
            )
        jobs.transition_reservation_operation(
            "owner", operation.operation_id, state="abandoned"
        )
        with self.assertRaisesRegex(ValueError, "reservation_operation_state_conflict"):
            jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="completed"
            )

    def test_concurrent_identical_reservation_terminal_transitions_are_idempotent(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-concurrent-terminal", operation_kind="reserve",
        )
        barrier = Barrier(2)

        def finish():
            barrier.wait(timeout=5)
            return jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="completed",
                reservation_id="0000000000000000000000000000000b", fencing_token=11,
                completion_result="same provider receipt",
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: finish(), range(2)))

        self.assertEqual([item.state for item in results], ["completed", "completed"])
        self.assertEqual(
            {item.reservation_id for item in results}, {"0000000000000000000000000000000b"}
        )
        self.assertEqual({item.fencing_token for item in results}, {11})
        persisted = jobs.get_reservation_operation("owner", operation.operation_id)
        self.assertEqual(persisted.state, "completed")
        self.assertEqual(persisted.completion_result, "same provider receipt")

    def test_concurrent_conflicting_reservation_terminal_transitions_cannot_both_commit(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(jobs,
            "owner", self.job.job_id, device_id=self.device.device.device_id,
            idempotency_key="reserve-conflicting-terminal", operation_kind="reserve",
        )
        barrier = Barrier(2)

        def finish(reservation_id):
            barrier.wait(timeout=5)
            try:
                return jobs.transition_reservation_operation(
                    "owner", operation.operation_id, state="completed",
                    reservation_id=reservation_id, fencing_token=13,
                ).reservation_id
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(finish, ("0000000000000000000000000000000c", "0000000000000000000000000000000d")))

        self.assertEqual(
            sum(item in {"0000000000000000000000000000000c", "0000000000000000000000000000000d"} for item in results), 1
        )
        self.assertEqual(results.count("reservation_operation_terminal_conflict"), 1)
        persisted = jobs.get_reservation_operation("owner", operation.operation_id)
        self.assertIn(persisted.reservation_id, {"0000000000000000000000000000000c", "0000000000000000000000000000000d"})
        self.assertEqual(persisted.state, "completed")

    def test_job_reads_reject_invalid_owner_and_job_identifiers(self):
        with self.assertRaisesRegex(ValueError, "invalid_owner"):
            self.jobs.get_job(" ", self.job.job_id)
        with self.assertRaisesRegex(ValueError, "invalid_job_id"):
            self.jobs.get_job("owner", "../not-a-job")
        with self.assertRaisesRegex(ValueError, "invalid_owner"):
            self.jobs.list_jobs(" ")

    def test_job_reads_remain_owner_scoped(self):
        self.assertIsNone(self.jobs.get_job("another-owner", self.job.job_id))
        self.assertEqual(self.jobs.list_jobs("another-owner"), [])


    def test_reservation_operation_boundaries_reject_unencodable_text(self):
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=self._reservation_test_cipher()
        )
        operation = self._begin_reservation_operation(
            jobs, "owner", self.job.job_id,
            device_id=self.device.device.device_id,
            idempotency_key="reject-unencodable-journal-boundaries",
            operation_kind="cancel",
        )
        invalid_owner = "owner-" + chr(0xD800)
        with self.assertRaisesRegex(ValueError, "invalid_owner"):
            jobs.record_reservation_operation_outcome(
                invalid_owner, operation.operation_id,
                lease_token="a" * 43,
                reservation_id="0000000000000000000000000000000e",
                fencing_token=14,
            )
        with self.assertRaisesRegex(ValueError, "invalid_owner"):
            jobs.transition_reservation_operation(
                invalid_owner, operation.operation_id, state="abandoned",
            )
        with self.assertRaisesRegex(ValueError, "invalid_completion_result"):
            jobs.transition_reservation_operation(
                "owner", operation.operation_id, state="abandoned",
                completion_result=chr(0xD800),
            )
        persisted = jobs.get_reservation_operation("owner", operation.operation_id)
        self.assertEqual(persisted.state, "pending")
        self.assertIsNone(persisted.reservation_id)
        self.assertIsNone(persisted.completion_result)

    def test_reservation_operation_lookup_and_retry_reject_malformed_owner_unicode(self):
        malformed_owner = "owner-" + chr(0xD800)
        with self.assertRaisesRegex(ValueError, "invalid_owner"):
            self.jobs.get_reservation_operation(malformed_owner, "0" * 32)
        with self.assertRaisesRegex(ValueError, "invalid_owner"):
            self.jobs.retry_job(malformed_owner, self.job.job_id)


class InferenceTimestampContractTests(unittest.TestCase):
    def test_stamp_rejects_naive_datetime(self):
        from datetime import datetime

        with self.assertRaisesRegex(ValueError, "timestamp_must_be_timezone_aware_datetime"):
            _stamp(datetime(2027, 1, 2, 12, 0, 0))

    def test_stamp_rejects_non_datetime_values(self):
        for value in (None, "2027-01-02T12:00:00Z", 0):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "timestamp_must_be_timezone_aware_datetime"):
                    _stamp(value)

    def test_stamp_normalizes_aware_datetime_to_utc(self):
        from datetime import datetime, timedelta, timezone

        value = datetime(2027, 1, 2, 15, 0, 0, tzinfo=timezone(timedelta(hours=3)))
        self.assertEqual(_stamp(value), "2027-01-02T12:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
