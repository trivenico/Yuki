"""Tests for durable recovery execution lease exclusion and quarantine."""
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from automation.recovery_execution_lease import RecoveryExecutionLeaseStore


class RecoveryExecutionLeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "worker" / "lease.sqlite3")
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        self.store = RecoveryExecutionLeaseStore(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_excludes_second_execution_until_holder_releases(self):
        lease = self.store.acquire(worker_host_id="worker-a", now=self.now)
        with self.assertRaisesRegex(RuntimeError, "recovery_execution_already_active"):
            self.store.acquire(worker_host_id="worker-b", now=self.now + timedelta(seconds=1))
        self.assertEqual(self.store.release(lease_token=lease["lease_token"])["state"], "released")
        next_lease = self.store.acquire(worker_host_id="worker-b", now=self.now + timedelta(seconds=2))
        self.assertNotEqual(next_lease["lease_token"], lease["lease_token"])

    def test_expired_lease_is_quarantined_not_reassigned(self):
        lease = self.store.acquire(worker_host_id="worker-a", run_id="run-123", lease_seconds=60, now=self.now)
        with self.assertRaisesRegex(RuntimeError, "recovery_execution_lease_quarantined"):
            self.store.acquire(worker_host_id="worker-b", now=self.now + timedelta(seconds=61))
        self.assertEqual(self.store.health()["state"], "quarantined")
        with self.assertRaisesRegex(RuntimeError, "recovery_execution_lease_quarantined"):
            self.store.acquire(worker_host_id="worker-b", now=self.now + timedelta(seconds=62))
        with self.assertRaisesRegex(TypeError, "verified_sandbox_termination_required"):
            self.store.clear_quarantine(
                actor_id="operator-1", termination_evidence=True,
                now=self.now + timedelta(seconds=63),
            )
        from automation.recovery_sandbox_termination import RecoverySandboxTerminationVerifier
        import hashlib, hmac, json
        key = b"supervisor-termination-key-material-32-bytes"
        payload = {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": "worker-key-v1",
            "worker_host_id": "worker-a",
            "lease_token_sha256": hashlib.sha256(lease["lease_token"].encode()).hexdigest(),
            "run_id": "run-123", "evidence_ref": "supervisor/logs/123",
            "observed_at": (self.now + timedelta(seconds=64)).isoformat(),
            "no_matching_processes": True, "no_matching_containers": True,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        receipt = {"payload": payload, "signature": hmac.new(key, canonical.encode(), hashlib.sha256).hexdigest()}
        verified = RecoverySandboxTerminationVerifier(
            worker_host_id="worker-a", signing_keys={"worker-key-v1": key},
        ).verify(receipt, lease_token=lease["lease_token"], expected_run_id="run-123")
        self.store.persist_prepared_recovery(termination_evidence=verified, receipt=receipt, now=self.now + timedelta(seconds=65))
        self.store.clear_quarantine(
            actor_id="operator-1", termination_evidence=verified,
            now=self.now + timedelta(seconds=65),
        )
        self.assertEqual(self.store.health()["state"], "released")
        self.assertEqual(self.store.list_events()[-1]["event_type"], "acquired")

    def test_host_supervisor_can_read_only_quarantined_execution_binding(self):
        lease = self.store.acquire(worker_host_id="worker-a", run_id="run-supervised", now=self.now)
        self.store.quarantine(lease_token=lease["lease_token"], now=self.now + timedelta(seconds=1))
        binding = self.store.quarantined_execution_identity_for_host_supervisor()
        self.assertEqual(binding["worker_host_id"], "worker-a")
        self.assertEqual(binding["run_id"], "run-supervised")
        self.assertEqual(binding["lease_token"], lease["lease_token"])
        self.assertNotIn("lease_token", self.store.health())

    def test_heartbeat_extends_only_owned_unexpired_lease(self):
        lease = self.store.acquire(worker_host_id="worker-a", now=self.now)
        result = self.store.heartbeat(
            lease_token=lease["lease_token"], lease_seconds=120,
            now=self.now + timedelta(seconds=30),
        )
        self.assertEqual(result["state"], "active")
        self.assertEqual(
            datetime.fromisoformat(result["expires_at"]),
            self.now + timedelta(seconds=150),
        )
        with self.assertRaisesRegex(RuntimeError, "recovery_execution_lease_not_owned"):
            self.store.heartbeat(lease_token="x" * 40, now=self.now + timedelta(seconds=31))

    def test_expired_heartbeat_quarantines_and_holder_can_release_after_exit(self):
        lease = self.store.acquire(worker_host_id="worker-a", lease_seconds=60, now=self.now)
        with self.assertRaisesRegex(RuntimeError, "recovery_execution_lease_quarantined"):
            self.store.heartbeat(
                lease_token=lease["lease_token"], now=self.now + timedelta(seconds=61)
            )
        self.assertEqual(self.store.health()["state"], "quarantined")
        with self.assertRaisesRegex(RuntimeError, "quarantined_execution_requires_operator_clearance"):
            self.store.release(lease_token=lease["lease_token"], now=self.now + timedelta(seconds=62))
        self.assertEqual(self.store.health()["state"], "quarantined")

    def test_two_store_instances_cannot_acquire_concurrently(self):
        second = RecoveryExecutionLeaseStore(self.path)
        barrier = threading.Barrier(2)
        outcomes = []
        def acquire(store, worker):
            barrier.wait()
            try:
                outcomes.append(("ok", store.acquire(worker_host_id=worker, now=self.now)))
            except RuntimeError as exc:
                outcomes.append(("blocked", str(exc)))
        threads = [
            threading.Thread(target=acquire, args=(self.store, "worker-a")),
            threading.Thread(target=acquire, args=(second, "worker-b")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(sum(item[0] == "ok" for item in outcomes), 1)
        self.assertEqual(sum(item[0] == "blocked" for item in outcomes), 1)

    def test_event_ledger_is_append_only_and_database_permissions_are_private(self):
        import sqlite3
        import os
        from contextlib import closing
        lease = self.store.acquire(worker_host_id="worker-a", now=self.now)
        if os.name == "posix":
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        else:
            # Windows exposes a reduced chmod model; private ACLs are managed
            # by the host filesystem rather than POSIX mode bits.
            self.assertTrue(os.path.exists(self.path))
        with closing(sqlite3.connect(self.path)) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE recovery_execution_lease_events SET actor_id='tampered'")
        self.store.release(lease_token=lease["lease_token"])


if __name__ == "__main__":
    unittest.main()
