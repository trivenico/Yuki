import sqlite3
from contextlib import closing
import tempfile
import threading
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.auth import BuiltInAuthService
from core.device_agent import DeviceAgentService
from core.device_pairing import DevicePairingError, DevicePairingService
from core.device_resource_reservations import (
    CapacityUnavailable,
    DeviceResourceReservationService,
    ReservationConflict,
    StaleReservation,
)


class Clock:
    def __init__(self):
        self.value = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += timedelta(seconds=seconds)


class AuthenticatedReservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.auth.bootstrap_admin("owner.one", "A sufficiently secure password 1!")
        self.session = self.auth.authenticate("owner.one", "A sufficiently secure password 1!")
        self.auth.create_account("owner.two", "Another sufficiently secure password 2!")
        self.other_session = self.auth.authenticate("owner.two", "Another sufficiently secure password 2!")
        self.pairing = DevicePairingService(root / "pairing.sqlite")
        challenge = self.pairing.create_pairing_challenge(self.session.user.user_id)
        self.device = self.pairing.pair_device(challenge.code, "Yuki test node")
        self.clock = Clock()
        self.service = DeviceResourceReservationService(
            root / "reservations.sqlite", self.auth, self.pairing,
            lease_seconds=30, capacity_max_age_seconds=60, clock=self.clock,
        )
        self.agent = DeviceAgentService(
            self.pairing.database_path, self.pairing,
            reservation_service=self.service,
        )
        self.agent.heartbeat(
            self.device.token, sequence=1, status="idle",
            capabilities={
                "ram_available_bytes": 1000,
                "cpu_millicores": 1500,
                "gpus": [{"memory_available_bytes": 500}],
            },
        )

    def reserve(self, task="task-a", key="key-a", secret=None, **overrides):
        args = dict(memory_bytes=400, cpu_millicores=500, gpu_memory_bytes=100)
        args.update(overrides)
        return self.service.reserve(
            self.session.token, self.device.device.device_id, task,
            idempotency_key=key,
            reservation_secret=secret or f"reservation-secret-for-{key}-with-high-entropy",
            **args,
        )

    def test_reservation_ledger_must_not_share_pairing_database(self):
        with self.assertRaisesRegex(ValueError, "must_be_separate_from_pairing_database"):
            DeviceResourceReservationService(
                self.pairing.database_path, self.auth, self.pairing,
            )

    def test_capacity_source_sequence_rejects_out_of_order_updates(self):
        first_generation = self.service.publish_capacity(
            self.device.token, memory_bytes=900, cpu_millicores=1200,
            gpu_memory_bytes=400, source_sequence=10,
        )
        stale_generation = self.service.publish_capacity(
            self.device.token, memory_bytes=100, cpu_millicores=100,
            gpu_memory_bytes=0, source_sequence=9,
        )
        self.assertEqual(stale_generation, first_generation)
        with self.assertRaises(CapacityUnavailable):
            self.service.reserve(
                self.session.token, self.device.device.device_id, "sequence-check",
                memory_bytes=950, cpu_millicores=100,
                idempotency_key="sequence-check",
                reservation_secret="sequence-check-secret-with-enough-entropy",
            )
        newer_generation = self.service.publish_capacity(
            self.device.token, memory_bytes=1100, cpu_millicores=1400,
            gpu_memory_bytes=450, source_sequence=11,
        )
        self.assertEqual(newer_generation, first_generation + 1)

    def test_capacity_publication_requires_valid_paired_device_credential(self):
        with self.assertRaises(PermissionError):
            self.service.publish_capacity("not-a-device-token", memory_bytes=1, cpu_millicores=1)

    def test_capacity_is_bound_to_device_owner_and_device_id(self):
        other_challenge = self.pairing.create_pairing_challenge(self.other_session.user.user_id)
        other_device = self.pairing.pair_device(other_challenge.code, "Other node")
        # The authenticated owner cannot address another owner's paired
        # device; reject at the ownership fence before checking capacity.
        with self.assertRaises(DevicePairingError):
            self.service.reserve(
                self.session.token, other_device.device.device_id, "task",
                memory_bytes=1, cpu_millicores=1, idempotency_key="other-device",
                reservation_secret="other-device-secret-with-enough-entropy",
            )

    def test_reservation_owner_is_derived_from_authenticated_session(self):
        with self.assertRaises(PermissionError):
            self.service.reserve(
                "forged-session", self.device.device.device_id, "task",
                memory_bytes=1, cpu_millicores=1, idempotency_key="forged",
                reservation_secret="forged-session-secret-with-enough-entropy",
            )
        # The device belongs to another authenticated owner; the pairing
        # service rejects the ownership mismatch before capacity evaluation.
        with self.assertRaises(DevicePairingError):
            self.service.reserve(
                self.other_session.token, self.device.device.device_id, "task",
                memory_bytes=1, cpu_millicores=1, idempotency_key="cross-owner",
                reservation_secret="cross-owner-secret-with-enough-entropy",
            )

    def test_capacity_is_owner_scoped_to_authenticated_paired_device(self):
        other_challenge = self.pairing.create_pairing_challenge(self.other_session.user.user_id)
        other_device = self.pairing.pair_device(other_challenge.code, "Other node")
        self.service.publish_capacity(other_device.token, memory_bytes=10, cpu_millicores=10)
        with self.assertRaises(DevicePairingError):
            self.service.reserve(
                self.session.token, other_device.device.device_id, "task",
                memory_bytes=1, cpu_millicores=1, idempotency_key="cross",
                reservation_secret="cross-owner-secret-with-enough-entropy",
            )

    def test_reservation_accounts_for_memory_cpu_and_gpu(self):
        self.reserve()
        # The service preserves a 5% host safety margin: keep the first two
        # reservations within 95% of the published RAM/CPU/GPU capacity.
        self.reserve(task="task-b", key="key-b", memory_bytes=550,
                     cpu_millicores=900, gpu_memory_bytes=370)
        # The next request exceeds the remaining safe RAM capacity (950 bytes),
        # even though the raw heartbeat still reports 1000 bytes.
        with self.assertRaises(CapacityUnavailable):
            self.reserve(task="task-c", key="key-c", memory_bytes=1)

    def test_large_active_reservation_totals_fail_closed_without_sqlite_overflow(self):
        capacity = 2**60
        self.service.publish_capacity(
            self.device.token, memory_bytes=capacity,
            cpu_millicores=capacity, gpu_memory_bytes=capacity,
        )
        now = self.service.clock()
        expires = (now + timedelta(seconds=20)).isoformat(timespec="microseconds")
        db = sqlite3.connect(self.service.path)
        try:
            for index in range(9):
                db.execute(
                    """INSERT INTO resource_reservations(
                        reservation_id,owner_id,device_id,task_id,idempotency_key,
                        memory_bytes,cpu_millicores,gpu_memory_bytes,fencing_token,
                        token_hash,created_at,expires_at,status
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (f"{index:032x}", self.session.user.user_id,
                     self.device.device.device_id, f"overflow-task-{index}",
                     f"overflow-key-{index}", capacity, capacity, capacity,
                     index + 1, "0" * 64, now.isoformat(), expires, "active"),
                )
            db.commit()
        finally:
            db.close()
        with self.assertRaises(CapacityUnavailable):
            self.reserve(task="overflow-check", key="overflow-check",
                         memory_bytes=1, cpu_millicores=1, gpu_memory_bytes=1)

    def test_concurrent_reservations_cannot_overcommit(self):
        barrier = threading.Barrier(3)
        outcomes = []
        lock = threading.Lock()

        def attempt(index):
            barrier.wait()
            try:
                self.reserve(task=f"task-{index}", key=f"key-{index}",
                             memory_bytes=600, cpu_millicores=800)
                outcome = "ok"
            except CapacityUnavailable:
                outcome = "full"
            with lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=5)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertCountEqual(outcomes, ["ok", "full"])

    def test_stale_and_future_capacity_snapshots_fail_closed(self):
        self.clock.advance(61)
        with self.assertRaisesRegex(CapacityUnavailable, "capacity_snapshot_stale"):
            self.reserve()
        self.clock.value -= timedelta(seconds=100)
        with self.assertRaisesRegex(CapacityUnavailable, "capacity_snapshot_stale"):
            self.reserve()

    def test_lost_response_retry_recovers_same_active_reservation(self):
        first = self.reserve()
        recovered = self.reserve()
        self.assertEqual(recovered.reservation_id, first.reservation_id)
        self.assertEqual(recovered.fencing_token, first.fencing_token)
        self.assertEqual(recovered.token, first.token)
        self.assertNotIn(first.token, repr(first))
        self.assertNotIn(first.token, repr(recovered))

    def test_wrong_secret_and_changed_request_cannot_recover(self):
        self.reserve()
        with self.assertRaises(ReservationConflict):
            self.reserve(secret="different-secret-with-enough-entropy-123")
        with self.assertRaises(ReservationConflict):
            self.reserve(memory_bytes=401)

    def test_expired_idempotent_retry_persists_terminal_lease_state(self):
        reservation = self.reserve()
        self.clock.advance(31)

        with self.assertRaisesRegex(
            StaleReservation, "idempotent_reservation_is_no_longer_active"
        ):
            self.reserve()

        db = sqlite3.connect(self.service.path)
        try:
            status = db.execute(
                "SELECT status FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()[0]
        finally:
            db.close()
        self.assertEqual(status, "expired")

    def test_expiry_recovery_marks_only_bounded_expired_batch(self):
        first = self.reserve(task="expiry-a", key="expiry-a")
        second = self.reserve(task="expiry-b", key="expiry-b")
        self.clock.advance(31)
        self.assertEqual(self.service.expire_stale_reservations(limit=1), 1)
        db = sqlite3.connect(self.service.path)
        try:
            statuses = dict(db.execute(
                "SELECT reservation_id,status FROM resource_reservations"
            ).fetchall())
        finally:
            db.close()
        # Both reservations can share the same expiry timestamp; tie-breaking
        # is intentionally by reservation ID, not creation order.
        self.assertCountEqual(statuses.values(), ["expired", "active"])
        self.assertEqual(self.service.expire_stale_reservations(limit=10), 1)
        self.assertEqual(self.service.expire_stale_reservations(limit=10), 0)
        with self.assertRaises(StaleReservation):
            self.service.renew(self.device.token, first.reservation_id, first.token,
                               fencing_token=first.fencing_token)

    def test_expiry_recovery_rejects_unbounded_or_invalid_batches(self):
        for limit in (0, -1, 10_001, True, 1.5):
            with self.subTest(limit=limit), self.assertRaisesRegex(
                ValueError, "invalid_expiry_batch_limit"
            ):
                self.service.expire_stale_reservations(limit=limit)

    def test_expired_reservation_is_not_resurrected(self):
        first = self.reserve()
        self.clock.advance(31)
        with self.assertRaises(StaleReservation):
            self.reserve()
        self.assertEqual(first.status, "active")

    def test_active_reservation_fence_runs_callback_under_ledger_lock(self):
        reservation = self.reserve(task="inference-task", key="inference-key")
        observed = []

        def verify_lock(row):
            observed.append((row["status"], row["fencing_token"]))
            # A second writer must not be able to release/replace the fence
            # until the dependent state transition has completed.
            competing = sqlite3.connect(self.service.path, timeout=0.01)
            try:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    competing.execute("BEGIN IMMEDIATE")
            finally:
                competing.close()
            return "accepted"

        result = self.service.with_active_reservation(
            self.session.user.user_id, self.device.device.device_id,
            "inference-task", reservation.reservation_id,
            reservation.fencing_token, verify_lock,
        )

        self.assertEqual(result, "accepted")
        self.assertEqual(observed, [("active", reservation.fencing_token)])

    def test_release_active_reservation_replays_exact_terminal_fence(self):
        reservation = self.reserve(task="inference-release", key="inference-release")
        calls = []

        def acknowledge(row):
            calls.append((row["status"], row["fencing_token"]))
            return "acknowledged"

        first = self.service.release_active_reservation(
            self.session.user.user_id, self.device.device.device_id,
            "inference-release", reservation.reservation_id,
            reservation.fencing_token, acknowledge,
        )
        replay = self.service.release_active_reservation(
            self.session.user.user_id, self.device.device.device_id,
            "inference-release", reservation.reservation_id,
            reservation.fencing_token, acknowledge,
        )

        self.assertEqual(first, "acknowledged")
        self.assertEqual(replay, "acknowledged")
        self.assertEqual(
            calls,
            [("active", reservation.fencing_token), ("released", reservation.fencing_token)],
        )
        with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
            self.service.release_active_reservation(
                self.session.user.user_id, self.device.device.device_id,
                "inference-release", reservation.reservation_id,
                reservation.fencing_token + 1, acknowledge,
            )
        with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
            self.service.release_active_reservation(
                self.session.user.user_id, self.device.device.device_id,
                "different-task", reservation.reservation_id,
                reservation.fencing_token, acknowledge,
            )

    def test_release_active_reservation_replays_expired_terminal_fence(self):
        reservation = self.reserve(task="expired-release", key="expired-release")
        self.clock.advance(31)
        self.assertEqual(self.service.expire_stale_reservations(limit=10), 1)
        calls = []
        result = self.service.release_active_reservation(
            self.session.user.user_id, self.device.device.device_id,
            "expired-release", reservation.reservation_id,
            reservation.fencing_token,
            lambda row: calls.append(row["status"]) or "acknowledged",
        )
        self.assertEqual(result, "acknowledged")
        self.assertEqual(calls, ["expired"])

    def test_active_reservation_fence_rejects_wrong_task_or_fence(self):
        reservation = self.reserve(task="inference-task", key="inference-key")
        for task_id, fence in (
            ("different-task", reservation.fencing_token),
            ("inference-task", reservation.fencing_token + 1),
        ):
            with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
                self.service.with_active_reservation(
                    self.session.user.user_id, self.device.device.device_id,
                    task_id, reservation.reservation_id, fence, lambda row: self.fail("callback ran"),
                )

    def test_active_reservation_fence_rejects_released_and_expired_leases(self):
        reservation = self.reserve(task="inference-task", key="inference-key")
        self.assertTrue(self.service.release(
            self.device.token, reservation.reservation_id, reservation.token,
            fencing_token=reservation.fencing_token,
        ))
        with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
            self.service.with_active_reservation(
                self.session.user.user_id, self.device.device.device_id,
                "inference-task", reservation.reservation_id,
                reservation.fencing_token, lambda row: self.fail("released callback ran"),
            )

        active = self.reserve(task="another-task", key="another-key")
        self.clock.advance(31)
        with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
            self.service.with_active_reservation(
                self.session.user.user_id, self.device.device.device_id,
                "another-task", active.reservation_id,
                active.fencing_token, lambda row: self.fail("expired callback ran"),
            )

    def test_active_reservation_fence_rolls_back_when_callback_fails(self):
        reservation = self.reserve(task="inference-task", key="inference-key")
        with self.assertRaisesRegex(RuntimeError, "dependent_transition_failed"):
            self.service.with_active_reservation(
                self.session.user.user_id, self.device.device.device_id,
                "inference-task", reservation.reservation_id,
                reservation.fencing_token,
                lambda row: (_ for _ in ()).throw(RuntimeError("dependent_transition_failed")),
            )
        self.assertEqual(
            self.service.with_active_reservation(
                self.session.user.user_id, self.device.device.device_id,
                "inference-task", reservation.reservation_id,
                reservation.fencing_token, lambda row: row["status"],
            ),
            "active",
        )

    def test_renew_and_release_require_secret_and_fencing_token(self):
        reservation = self.reserve()
        with self.assertRaises(StaleReservation):
            self.service.renew(self.device.token, reservation.reservation_id, "wrong-secret-value-with-sufficient-length",
                               fencing_token=reservation.fencing_token)
        with self.assertRaises(StaleReservation):
            self.service.renew(self.device.token, reservation.reservation_id, reservation.token,
                               fencing_token=reservation.fencing_token + 1)
        self.clock.advance(1)
        expiry = self.service.renew(self.device.token, reservation.reservation_id,
                                    reservation.token, fencing_token=reservation.fencing_token)
        self.assertGreater(datetime.fromisoformat(expiry), datetime.fromisoformat(reservation.expires_at))
        self.assertTrue(self.service.release(self.device.token, reservation.reservation_id, reservation.token,
                                             fencing_token=reservation.fencing_token))
        self.assertFalse(self.service.release(self.device.token, reservation.reservation_id,
                                              reservation.token, fencing_token=reservation.fencing_token))

    def test_reservation_secret_cannot_be_used_from_another_device(self):
        reservation = self.reserve()
        second_challenge = self.pairing.create_pairing_challenge(
            self.session.user.user_id
        )
        second_device = self.pairing.pair_device(second_challenge.code, "Second node")
        with self.assertRaises(StaleReservation):
            self.service.renew(
                second_device.token, reservation.reservation_id, reservation.token,
                fencing_token=reservation.fencing_token,
            )
        self.assertFalse(self.service.release(
            second_device.token, reservation.reservation_id, reservation.token,
            fencing_token=reservation.fencing_token,
        ))
        # Advance the deterministic test clock so the renewal has a later expiry.
        self.clock.advance(1)
        expiry = self.service.renew(
            self.device.token, reservation.reservation_id, reservation.token,
            fencing_token=reservation.fencing_token,
        )
        self.assertGreater(datetime.fromisoformat(expiry),
                           datetime.fromisoformat(reservation.expires_at))

    def test_reservation_secret_cannot_be_used_by_a_different_owner(self):
        reservation = self.reserve()
        challenge = self.pairing.create_pairing_challenge(
            self.other_session.user.user_id
        )
        other_device = self.pairing.pair_device(challenge.code, "Other owner's node")

        with self.assertRaises(StaleReservation):
            self.service.renew(
                other_device.token, reservation.reservation_id, reservation.token,
                fencing_token=reservation.fencing_token,
            )
        self.assertFalse(self.service.release(
            other_device.token, reservation.reservation_id, reservation.token,
            fencing_token=reservation.fencing_token,
        ))
        # Unauthorized attempts must not renew the lease. Advance the
        # deterministic clock before verifying the rightful owner's renewal.
        self.clock.advance(1)
        expiry = self.service.renew(
            self.device.token, reservation.reservation_id, reservation.token,
            fencing_token=reservation.fencing_token,
        )
        self.assertGreater(
            datetime.fromisoformat(expiry),
            datetime.fromisoformat(reservation.expires_at),
        )

    def test_renewal_requires_authenticated_paired_device(self):
        reservation = self.reserve()
        self.assertIsNone(
            self.service.renew(
                "not-a-device-token", reservation.reservation_id, reservation.token,
                fencing_token=reservation.fencing_token,
            )
        )

    def test_fencing_tokens_increase_after_release(self):
        first = self.reserve()
        self.service.release(self.device.token, first.reservation_id, first.token, fencing_token=first.fencing_token)
        second = self.reserve(task="task-b", key="key-b")
        self.assertGreater(second.fencing_token, first.fencing_token)

    def test_idempotency_key_cannot_change_request_or_owner(self):
        first = self.reserve()
        with self.assertRaises(ReservationConflict):
            self.reserve(task="different-task")
        with self.assertRaises(DevicePairingError):
            self.service.reserve(
                self.other_session.token, self.device.device.device_id, "task-a",
                memory_bytes=400, cpu_millicores=500, gpu_memory_bytes=100,
                idempotency_key="key-a",
                reservation_secret="reservation-secret-for-key-a-with-high-entropy",
            )
        self.assertTrue(first.reservation_id)

    def test_secrets_are_hashed_not_persisted(self):
        reservation = self.reserve()
        db = sqlite3.connect(self.service.path)
        try:
            stored = db.execute(
                "SELECT token_hash FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()[0]
        finally:
            db.close()
        self.assertNotEqual(stored, reservation.token)
        self.assertEqual(len(stored), 64)

    def test_validation_rejects_bool_and_short_secret(self):
        with self.assertRaisesRegex(ValueError, "invalid_cpu_millicores"):
            self.reserve(cpu_millicores=True)
        with self.assertRaisesRegex(ValueError, "invalid_reservation_secret"):
            self.reserve(secret="too-short")


    def test_reservation_admission_is_serialized_against_device_revocation(self):
        entered = threading.Event()
        release = threading.Event()
        revoke_started = threading.Event()
        revoked = threading.Event()
        failures = []
        original = self.service._reserve_for_active_device

        def blocked(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test_release_timeout")
            return original(*args, **kwargs)

        self.service._reserve_for_active_device = blocked

        def reserve():
            try:
                self.reserve(task="race-task", key="race-key")
            except Exception as exc:
                failures.append(exc)

        def revoke():
            revoke_started.set()
            try:
                self.pairing.revoke_device(
                    self.session.user.user_id, self.device.device.device_id
                )
                revoked.set()
            except Exception as exc:
                failures.append(exc)

        worker = threading.Thread(target=reserve)
        worker.start()
        self.assertTrue(entered.wait(3))
        revoker = threading.Thread(target=revoke)
        revoker.start()
        self.assertTrue(revoke_started.wait(3))
        self.assertFalse(revoked.wait(0.1))
        release.set()
        worker.join(3)
        revoker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(revoker.is_alive())
        self.assertFalse(failures)
        self.assertTrue(revoked.is_set())

    def test_capacity_publication_is_serialized_against_device_revocation(self):
        entered = threading.Event()
        release = threading.Event()
        revoke_started = threading.Event()
        revoked = threading.Event()
        failures = []
        original = self.service._publish_capacity_for_device

        def blocked(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test_release_timeout")
            return original(*args, **kwargs)

        self.service._publish_capacity_for_device = blocked

        def publish():
            try:
                self.service.publish_capacity(
                    self.device.token, memory_bytes=1000,
                    cpu_millicores=1500, gpu_memory_bytes=500,
                    source_sequence=2,
                )
            except Exception as exc:
                failures.append(exc)

        def revoke():
            revoke_started.set()
            try:
                self.pairing.revoke_device(
                    self.session.user.user_id, self.device.device.device_id
                )
                revoked.set()
            except Exception as exc:
                failures.append(exc)

        worker = threading.Thread(target=publish)
        worker.start()
        self.assertTrue(entered.wait(3))
        revoker = threading.Thread(target=revoke)
        revoker.start()
        self.assertTrue(revoke_started.wait(3))
        self.assertFalse(revoked.wait(0.1))
        release.set()
        worker.join(3)
        revoker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(revoker.is_alive())
        self.assertFalse(failures)
        self.assertTrue(revoked.is_set())



    def test_empty_gpu_inventory_publishes_zero_gpu_capacity(self):
        self.agent.heartbeat(
            self.device.token, sequence=2, status="idle",
            capabilities={
                "ram_available_bytes": 1000,
                "cpu_millicores": 1500,
                "gpus": [],
            },
        )
        with self.assertRaises(CapacityUnavailable):
            self.reserve(
                task="requires-gpu", key="requires-gpu",
                memory_bytes=100, cpu_millicores=100, gpu_memory_bytes=1,
            )

    def test_heartbeat_without_capacity_fences_previous_snapshot(self):
        self.agent.heartbeat(
            self.device.token, sequence=2, status="idle", capabilities={}
        )
        with self.assertRaisesRegex(CapacityUnavailable, "capacity_snapshot_superseded"):
            self.reserve(task="after-unknown-capacity", key="after-unknown-capacity")

    def test_failed_capacity_publish_is_recoverable_from_outbox(self):
        original = self.service._publish_capacity_for_device
        with mock.patch.object(
            self.service, "_publish_capacity_for_device",
            side_effect=RuntimeError("ledger temporarily unavailable"),
        ):
            with self.assertRaisesRegex(RuntimeError, "temporarily unavailable"):
                self.agent.heartbeat(
                    self.device.token, sequence=2, status="idle",
                    capabilities={
                        "ram_available_bytes": 900,
                        "cpu_millicores": 1200,
                        "gpus": [{"memory_available_bytes": 400}],
                    },
                )
        self.assertTrue(self.agent.retry_pending_capacity(self.device.token))
        self.assertFalse(self.agent.retry_pending_capacity(self.device.token))
        reservation = self.reserve(
            task="after-outbox-recovery", key="after-outbox-recovery",
            memory_bytes=850, cpu_millicores=1100, gpu_memory_bytes=350,
        )
        self.assertEqual(reservation.status, "active")

    def test_offline_device_cannot_receive_new_reservation(self):
        with closing(sqlite3.connect(self.pairing.database_path)) as db, db:
            db.execute(
                "UPDATE device_agent_state SET last_seen_at=? WHERE device_id=?",
                ("2000-01-01T00:00:00+00:00", self.device.device.device_id),
            )
        with self.assertRaisesRegex(PermissionError, "paired_device_offline_or_degraded"):
            self.reserve(task="offline", key="offline")

    def test_degraded_device_cannot_receive_new_reservation(self):
        self.agent.heartbeat(
            self.device.token, sequence=2, status="degraded", capabilities={}
        )
        with self.assertRaisesRegex(PermissionError, "paired_device_offline_or_degraded"):
            self.reserve(task="degraded", key="degraded")

    def test_device_revocation_invalidates_active_reservations(self):
        reservation = self.reserve(task="revoke", key="revoke")
        self.assertTrue(self.agent.revoke_device(
            self.session.user.user_id, self.device.device.device_id
        ))
        with self.assertRaises(StaleReservation):
            self.service.with_active_reservation(
                reservation.owner_id, reservation.device_id, reservation.task_id,
                reservation.reservation_id, reservation.fencing_token,
                lambda row: row,
            )
    def test_capacity_cannot_shrink_below_active_reservations(self):
        self.reserve(task="protected", key="protected", memory_bytes=400,
                     cpu_millicores=500, gpu_memory_bytes=100)
        with self.assertRaisesRegex(CapacityUnavailable, "capacity_below_active_reservations"):
            self.service.publish_capacity(
                self.device.token, memory_bytes=300, cpu_millicores=400,
                gpu_memory_bytes=90,
            )

    def test_capacity_safety_margin_is_not_reservable_for_any_resource(self):
        resource_cases = (
            ("memory", 901, 0, 0),
            ("cpu", 0, 901, 0),
            ("gpu", 0, 0, 901),
        )
        for name, memory_bytes, cpu_millicores, gpu_memory_bytes in resource_cases:
            with self.subTest(resource=name):
                service = DeviceResourceReservationService(
                    Path(self.tmp.name) / f"margin-{name}.sqlite",
                    self.auth, self.pairing, capacity_safety_margin_ratio=0.10,
                )
                service.publish_capacity(
                    self.device.token, memory_bytes=1000, cpu_millicores=1000,
                    gpu_memory_bytes=1000,
                )
                with self.assertRaises(CapacityUnavailable):
                    service.reserve(
                        self.session.token, self.device.device.device_id,
                        f"margin-{name}", memory_bytes=memory_bytes,
                        cpu_millicores=cpu_millicores,
                        gpu_memory_bytes=gpu_memory_bytes,
                        idempotency_key=f"margin-{name}",
                        reservation_secret=f"margin-secret-{name}-with-enough-entropy-12345",
                    )

    def test_active_reservation_quotas_are_enforced(self):
        service = DeviceResourceReservationService(
            Path(self.tmp.name) / "quota.sqlite", self.auth, self.pairing,
            max_active_reservations_per_owner=1,
            max_active_reservations_per_device=1,
        )
        service.publish_capacity(
            self.device.token, memory_bytes=1000, cpu_millicores=1500,
            gpu_memory_bytes=500,
        )
        service.reserve(
            self.session.token, self.device.device.device_id, "quota-a",
            memory_bytes=10, cpu_millicores=10, gpu_memory_bytes=0,
            idempotency_key="quota-a",
            reservation_secret="quota-secret-a-with-enough-entropy-123",
        )
        with self.assertRaisesRegex(CapacityUnavailable, "owner_reservation_quota_exceeded"):
            service.reserve(
                self.session.token, self.device.device.device_id, "quota-b",
                memory_bytes=10, cpu_millicores=10, gpu_memory_bytes=0,
                idempotency_key="quota-b",
                reservation_secret="quota-secret-b-with-enough-entropy-123",
            )

    def test_naive_clock_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "clock_must_return_timezone_aware_datetime"):
            DeviceResourceReservationService(
                Path(self.tmp.name) / "naive.sqlite", self.auth, self.pairing,
                clock=lambda: datetime(2026, 12, 22),
            )

    def test_clock_with_undefined_utc_offset_is_rejected(self):
        from datetime import tzinfo

        class UndefinedOffset(tzinfo):
            def utcoffset(self, dt):
                return None

            def dst(self, dt):
                return None

        with self.assertRaisesRegex(ValueError, "clock_must_return_timezone_aware_datetime"):
            DeviceResourceReservationService(
                Path(self.tmp.name) / "undefined-offset.sqlite",
                self.auth, self.pairing,
                clock=lambda: datetime(2026, 12, 22, tzinfo=UndefinedOffset()),
            )


    def test_expiry_recovery_is_bounded_idempotent_and_preserves_live_leases(self):
        expired = []
        for index in range(3):
            expired.append(self.reserve(
                task=f"expiry-task-{index}",
                key=f"expiry-key-{index}",
                memory_bytes=10, cpu_millicores=10, gpu_memory_bytes=0,
            ))
            self.clock.advance(1)

        live = self.reserve(
            task="still-live", key="still-live",
            memory_bytes=10, cpu_millicores=10, gpu_memory_bytes=0,
        )
        # All three earlier leases have elapsed; the final lease has not.
        self.clock.advance(29)

        self.assertEqual(
            self.service.expire_stale_reservations(limit=2),
            2,
        )
        self.assertEqual(
            self.service.expire_stale_reservations(limit=2),
            1,
        )
        self.assertEqual(
            self.service.expire_stale_reservations(limit=2),
            0,
        )

        with closing(sqlite3.connect(self.service.path)) as db, db:
            statuses = dict(db.execute(
                "SELECT reservation_id,status FROM resource_reservations"
            ).fetchall())

        self.assertTrue(all(statuses[item.reservation_id] == "expired" for item in expired))
        self.assertEqual(statuses[live.reservation_id], "active")

    def test_fenced_renewal_extends_lease_and_runs_dependent_transition(self):
        reservation = self.reserve(task="renew-task", key="renew-key")
        self.clock.advance(1)
        observed = []
        with closing(sqlite3.connect(self.pairing.database_path)) as jobs_db, jobs_db:
            jobs_db.execute("BEGIN IMMEDIATE")
            expiry = self.service.renew_active_reservation(
                self.session.user.user_id, self.device.device.device_id,
                "renew-task", reservation.reservation_id,
                reservation.fencing_token,
                lambda row: observed.append(row["expires_at"]) or "committed",
            )
        self.assertEqual(expiry, "committed")
        with closing(sqlite3.connect(self.service.path)) as db, db:
            row = db.execute(
                "SELECT expires_at,status FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()
        self.assertEqual(row[0], observed[0])
        self.assertEqual(row[1], "active")
        self.assertGreater(datetime.fromisoformat(row[0]), datetime.fromisoformat(reservation.expires_at))

    def test_fenced_renewal_rolls_back_when_dependent_transition_fails(self):
        reservation = self.reserve(task="renew-rollback", key="renew-rollback")
        with self.assertRaisesRegex(RuntimeError, "dependent_transition_failed"):
            with closing(sqlite3.connect(self.pairing.database_path)) as jobs_db, jobs_db:
                jobs_db.execute("BEGIN IMMEDIATE")
                self.service.renew_active_reservation(
                    self.session.user.user_id, self.device.device.device_id,
                    "renew-rollback", reservation.reservation_id,
                    reservation.fencing_token,
                    lambda _row: (_ for _ in ()).throw(RuntimeError("dependent_transition_failed")),
                )
        with closing(sqlite3.connect(self.service.path)) as db, db:
            row = db.execute(
                "SELECT expires_at,status FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()
        self.assertEqual(row, (reservation.expires_at, "active"))

    def test_fenced_release_rolls_back_when_dependent_transition_fails(self):
        reservation = self.reserve(task="release-rollback", key="release-rollback")
        with self.assertRaisesRegex(RuntimeError, "dependent_transition_failed"):
            with closing(sqlite3.connect(self.pairing.database_path)) as jobs_db, jobs_db:
                jobs_db.execute("BEGIN IMMEDIATE")
                self.service.release_active_reservation(
                    self.session.user.user_id, self.device.device.device_id,
                    "release-rollback", reservation.reservation_id,
                    reservation.fencing_token,
                    lambda _row: (_ for _ in ()).throw(RuntimeError("dependent_transition_failed")),
                )
        with closing(sqlite3.connect(self.service.path)) as db, db:
            status = db.execute(
                "SELECT status FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()[0]
        self.assertEqual(status, "active")

    def test_fenced_release_rejects_wrong_identity_or_fencing_generation(self):
        reservation = self.reserve(task="release-fence", key="release-fence")
        with closing(sqlite3.connect(self.pairing.database_path)) as jobs_db, jobs_db:
            jobs_db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(StaleReservation):
                self.service.release_active_reservation(
                    self.session.user.user_id, self.device.device.device_id,
                    "different-task", reservation.reservation_id,
                    reservation.fencing_token,
                    lambda _row: self.fail("dependent transition must not run"),
                )
        with closing(sqlite3.connect(self.pairing.database_path)) as jobs_db, jobs_db:
            jobs_db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(StaleReservation):
                self.service.release_active_reservation(
                    self.session.user.user_id, self.device.device.device_id,
                    "release-fence", reservation.reservation_id,
                    reservation.fencing_token + 1,
                    lambda _row: self.fail("dependent transition must not run"),
                )

    def test_fenced_release_commits_dependent_transition_and_releases_exact_lease(self):
        reservation = self.reserve(task="release-commit", key="release-commit")
        observed = []
        with closing(sqlite3.connect(self.pairing.database_path)) as jobs_db, jobs_db:
            jobs_db.execute("BEGIN IMMEDIATE")
            outcome = self.service.release_active_reservation(
                self.session.user.user_id, self.device.device.device_id,
                "release-commit", reservation.reservation_id,
                reservation.fencing_token,
                lambda row: observed.append(dict(row)) or "job-transition-committed",
            )
        self.assertEqual(outcome, "job-transition-committed")
        self.assertEqual(observed[0]["reservation_id"], reservation.reservation_id)
        with closing(sqlite3.connect(self.service.path)) as db, db:
            status = db.execute(
                "SELECT status FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()[0]
        self.assertEqual(status, "released")
        with closing(sqlite3.connect(self.pairing.database_path)) as jobs_db, jobs_db:
            jobs_db.execute("BEGIN IMMEDIATE")
            replayed = []
            replay = self.service.release_active_reservation(
                self.session.user.user_id, self.device.device.device_id,
                "release-commit", reservation.reservation_id,
                reservation.fencing_token,
                lambda row: replayed.append(row["status"]) or "job-transition-already-committed",
            )
        self.assertEqual(replay, "job-transition-already-committed")
        self.assertEqual(replayed, ["released"])

    def test_fenced_renewal_rejects_expired_lease_without_running_callback(self):
        reservation = self.reserve(task="renew-expired", key="renew-expired")
        self.clock.advance(31)
        with closing(sqlite3.connect(self.pairing.database_path)) as jobs_db, jobs_db:
            jobs_db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(StaleReservation):
                self.service.renew_active_reservation(
                    self.session.user.user_id, self.device.device.device_id,
                    "renew-expired", reservation.reservation_id,
                    reservation.fencing_token,
                    lambda _row: self.fail("expired lease must not authorize transition"),
                )
        with closing(sqlite3.connect(self.service.path)) as db, db:
            status = db.execute(
                "SELECT status FROM resource_reservations WHERE reservation_id=?",
                (reservation.reservation_id,),
            ).fetchone()[0]
        self.assertEqual(status, "active")


if __name__ == "__main__":
    unittest.main()
