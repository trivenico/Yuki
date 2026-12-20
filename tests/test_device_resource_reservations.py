import os
import hashlib
import secrets
import sqlite3
import stat
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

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


class DeviceResourceReservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.service = DeviceResourceReservationService(
            Path(self.tmp.name) / "resources.sqlite",
            lease_seconds=30,
            capacity_max_age_seconds=60,
            clock=self.clock,
        )
        self.service.publish_capacity(
            "owner-a", "device-a", memory_bytes=1000,
            cpu_millicores=1500, gpu_memory_bytes=500,
        )

    def reserve(self, task="task-a", key="key-a", **overrides):
        args = dict(memory_bytes=400, cpu_millicores=500, gpu_memory_bytes=100)
        args.update(overrides)
        return self.service.reserve(
            "owner-a", "device-a", task, idempotency_key=key, **args
        )

    @unittest.skipUnless(os.name == "posix", "POSIX file mode contract")
    def test_reservation_database_is_private(self):
        database = Path(self.tmp.name) / "resources.sqlite"
        self.assertEqual(stat.S_IMODE(database.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(database.parent.stat().st_mode), 0o700)

    def test_reservation_accounts_for_all_resources(self):
        first = self.reserve()
        second = self.reserve(task="task-b", key="key-b",
                              memory_bytes=600, cpu_millicores=1000,
                              gpu_memory_bytes=400)
        self.assertEqual(first.status, "active")
        self.assertEqual(second.status, "active")
        with self.assertRaises(CapacityUnavailable):
            self.reserve(task="task-c", key="key-c", memory_bytes=1)

    def test_cpu_fraction_is_reserved_in_millicores(self):
        self.reserve(cpu_millicores=1000)
        with self.assertRaises(CapacityUnavailable):
            self.reserve(task="task-b", key="key-b", cpu_millicores=501)

    def test_concurrent_reservations_cannot_overcommit(self):
        barrier = threading.Barrier(3)
        outcomes = []
        lock = threading.Lock()

        def attempt(index):
            barrier.wait()
            try:
                result = self.reserve(
                    task=f"task-{index}", key=f"key-{index}",
                    memory_bytes=600, cpu_millicores=800,
                )
                value = ("ok", result.reservation_id)
            except CapacityUnavailable:
                value = ("full", None)
            with lock:
                outcomes.append(value)

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=5)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(sum(kind == "ok" for kind, _ in outcomes), 1)
        self.assertEqual(sum(kind == "full" for kind, _ in outcomes), 1)

    def test_stale_capacity_fails_closed(self):
        self.clock.advance(61)
        with self.assertRaisesRegex(CapacityUnavailable, "capacity_snapshot_stale"):
            self.reserve()

    def test_future_dated_capacity_snapshot_fails_closed(self):
        self.clock.advance(-1)
        with self.assertRaisesRegex(CapacityUnavailable, "capacity_snapshot_stale"):
            self.reserve()

    def test_non_ascii_reservation_token_is_rejected(self):
        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "invalid_reservation_token"):
            self.service.renew(
                reservation.reservation_id, "token-with-unicode-ñ",
                fencing_token=reservation.fencing_token,
            )

    def test_expired_lease_releases_capacity(self):
        first = self.reserve()
        self.clock.advance(31)
        second = self.reserve(task="task-b", key="key-b",
                              memory_bytes=1000, cpu_millicores=1500,
                              gpu_memory_bytes=500)
        self.assertNotEqual(first.reservation_id, second.reservation_id)

    def test_owner_scoped_recovery_lookups_never_return_secret_material(self):
        reservation = self.reserve(task="saga-task", key="saga-key")
        by_id = self.service.get_reservation_by_id("owner-a", reservation.reservation_id)
        by_key = self.service.get_reservation_by_idempotency_key("owner-a", "saga-key")
        self.assertEqual(by_id, by_key)
        self.assertEqual(by_id["reservation_id"], reservation.reservation_id)
        self.assertEqual(by_id["fencing_token"], reservation.fencing_token)
        self.assertNotIn("token", by_id)
        self.assertNotIn("token_hash", by_id)
        self.assertIsNone(self.service.get_reservation_by_id("owner-b", reservation.reservation_id))
        self.assertIsNone(self.service.get_reservation_by_idempotency_key("owner-b", "saga-key"))

    def test_active_reservation_fence_holds_ledger_write_lock(self):
        reservation = self.reserve(task="inference-task", key="inference-key")
        observed = []

        def verify_locked(row):
            observed.append((row["status"], row["fencing_token"]))
            competing = sqlite3.connect(self.service.path, timeout=0.01)
            try:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    competing.execute("BEGIN IMMEDIATE")
            finally:
                competing.close()
            return "accepted"

        result = self.service.with_active_reservation(
            "owner-a", "device-a", "inference-task", reservation.reservation_id,
            reservation.fencing_token, verify_locked,
        )
        self.assertEqual(result, "accepted")
        self.assertEqual(observed, [("active", reservation.fencing_token)])

    def test_active_reservation_fence_rejects_wrong_identity_or_generation(self):
        reservation = self.reserve(task="inference-task", key="inference-key")
        for owner, device, task, fence in (
            ("owner-b", "device-a", "inference-task", reservation.fencing_token),
            ("owner-a", "device-b", "inference-task", reservation.fencing_token),
            ("owner-a", "device-a", "different-task", reservation.fencing_token),
            ("owner-a", "device-a", "inference-task", reservation.fencing_token + 1),
        ):
            with self.subTest(owner=owner, device=device, task=task, fence=fence):
                with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
                    self.service.with_active_reservation(
                        owner, device, task, reservation.reservation_id, fence,
                        lambda row: self.fail("stale callback must not execute"),
                    )

    def test_active_reservation_fence_rejects_released_and_expired_leases(self):
        released = self.reserve(task="released-task", key="released-key")
        self.assertTrue(self.service.release(
            released.reservation_id, released.token,
            fencing_token=released.fencing_token,
        ))
        with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
            self.service.with_active_reservation(
                "owner-a", "device-a", "released-task", released.reservation_id,
                released.fencing_token, lambda row: self.fail("released callback must not execute"),
            )

        expired = self.reserve(task="expired-task", key="expired-key")
        self.clock.advance(31)
        with self.assertRaisesRegex(StaleReservation, "fence_not_active"):
            self.service.with_active_reservation(
                "owner-a", "device-a", "expired-task", expired.reservation_id,
                expired.fencing_token, lambda row: self.fail("expired callback must not execute"),
            )

    def test_active_reservation_fence_rolls_back_on_callback_failure(self):
        reservation = self.reserve(task="rollback-task", key="rollback-key")
        with self.assertRaisesRegex(RuntimeError, "dependent_transition_failed"):
            self.service.with_active_reservation(
                "owner-a", "device-a", "rollback-task", reservation.reservation_id,
                reservation.fencing_token,
                lambda row: (_ for _ in ()).throw(RuntimeError("dependent_transition_failed")),
            )
        self.assertEqual(
            self.service.with_active_reservation(
                "owner-a", "device-a", "rollback-task", reservation.reservation_id,
                reservation.fencing_token, lambda row: row["status"],
            ),
            "active",
        )

    def test_renew_and_release_require_token_and_fence(self):
        reservation = self.reserve()
        with self.assertRaises(StaleReservation):
            self.service.renew(reservation.reservation_id, "wrong-token-value-that-is-long-enough",
                               fencing_token=reservation.fencing_token)
        self.clock.advance(1)
        extended = self.service.renew(
            reservation.reservation_id, reservation.token,
            fencing_token=reservation.fencing_token,
        )
        self.assertGreater(datetime.fromisoformat(extended),
                           datetime.fromisoformat(reservation.expires_at))
        self.assertTrue(self.service.release(
            reservation.reservation_id, reservation.token,
            fencing_token=reservation.fencing_token,
        ))
        self.assertFalse(self.service.release(
            reservation.reservation_id, reservation.token,
            fencing_token=reservation.fencing_token,
        ))

    def test_fencing_tokens_increase_after_release(self):
        first = self.reserve()
        self.service.release(first.reservation_id, first.token,
                             fencing_token=first.fencing_token)
        second = self.reserve(task="task-b", key="key-b")
        self.assertGreater(second.fencing_token, first.fencing_token)

    def test_idempotent_retry_recovers_only_with_same_caller_secret(self):
        secret = secrets.token_urlsafe(32)
        first = self.reserve(reservation_secret=secret)
        repeated = self.reserve(reservation_secret=secret)
        self.assertEqual(repeated.reservation_id, first.reservation_id)
        self.assertEqual(repeated.fencing_token, first.fencing_token)
        self.assertEqual(repeated.token, secret)
        with self.assertRaisesRegex(ReservationConflict, "recovery_secret_required"):
            self.reserve()
        with self.assertRaisesRegex(ReservationConflict, "recovery_secret_required"):
            self.reserve(reservation_secret=secrets.token_urlsafe(32))
        with self.service._db() as db:
            row = db.execute(
                "SELECT token_hash FROM resource_reservations WHERE reservation_id=?",
                (first.reservation_id,),
            ).fetchone()
        self.assertEqual(row["token_hash"], hashlib.sha256(secret.encode("ascii")).hexdigest())
        self.assertNotEqual(row["token_hash"], secret)

    def test_recovery_secret_must_be_high_entropy_urlsafe_token(self):
        with self.assertRaisesRegex(ValueError, "invalid_reservation_secret"):
            self.reserve(reservation_secret="short")

    def test_idempotency_key_cannot_change_request(self):
        self.reserve()
        with self.assertRaises(ReservationConflict):
            self.reserve(task="different-task", key="key-a")

    def test_duplicate_active_task_is_rejected(self):
        self.reserve()
        with self.assertRaises(ReservationConflict):
            self.reserve(task="task-a", key="key-other")

    def test_accepts_urlsafe_identifiers_with_leading_dash_or_underscore(self):
        # Authenticated owner IDs are generated with secrets.token_urlsafe(), whose
        # first character may legally be '-' or '_'. Device/task identifiers also
        # use URL-safe alphabets and must not be rejected by the reservation layer.
        self.service.publish_capacity(
            "-owner", "_device", memory_bytes=1000,
            cpu_millicores=1500, gpu_memory_bytes=500,
        )
        reservation = self.service.reserve(
            "-owner", "_device", "-task",
            memory_bytes=100, cpu_millicores=100, gpu_memory_bytes=0,
            idempotency_key="_retry-key",
        )
        self.assertEqual(reservation.owner_id, "-owner")
        self.assertEqual(reservation.device_id, "_device")
        self.assertEqual(reservation.task_id, "-task")

    def test_validation_rejects_bool_and_bad_identifiers(self):
        with self.assertRaisesRegex(ValueError, "invalid_cpu_millicores"):
            self.reserve(cpu_millicores=True)
        with self.assertRaisesRegex(ValueError, "invalid_device_id"):
            self.service.publish_capacity(
                "owner-a", "../escape", memory_bytes=1,
                cpu_millicores=1,
            )

    def test_owner_isolation(self):
        with self.assertRaises(CapacityUnavailable):
            self.service.reserve(
                "owner-b", "device-a", "task-a", memory_bytes=1,
                cpu_millicores=1, idempotency_key="key-b",
            )


if __name__ == "__main__":
    unittest.main()
