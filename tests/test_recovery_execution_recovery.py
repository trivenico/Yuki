"""Tests for two-stage supervised recovery and explicit operator clearance."""
import hashlib
import tempfile
from contextlib import closing
import unittest
from datetime import datetime, timedelta, timezone

from automation.recovery_execution_lease import RecoveryExecutionLeaseStore
from automation.recovery_sandbox_termination import VerifiedSandboxTermination
from automation.recovery_execution_recovery import RecoveryExecutionRecoveryCoordinator


class FakeSupervisor:
    worker_host_id = "worker-a"

    def __init__(self):
        self.receipt = None
        self.calls = 0
        self.token = None
        self.run_id = None

    def terminate_and_attest(self, *, lease_token, run_id, evidence_ref):
        self.token, self.run_id = lease_token, run_id
        payload = {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": "test",
            "worker_host_id": self.worker_host_id,
            "lease_token_sha256": hashlib.sha256(lease_token.encode()).hexdigest(),
            "run_id": run_id, "evidence_ref": evidence_ref,
            "observed_at": self.observed_at,
            "no_matching_processes": True, "no_matching_containers": True,
        }
        self.receipt = {"payload": payload, "signature": "test-signature"}
        return self.receipt

    def verify_receipt(self, receipt, *, lease_token, run_id):
        self.calls += 1
        if receipt != self.receipt or lease_token != self.token or run_id != self.run_id:
            raise ValueError("receipt_binding_invalid")
        return VerifiedSandboxTermination(
            worker_host_id=self.worker_host_id,
            lease_token_sha256=hashlib.sha256(lease_token.encode()).hexdigest(),
            run_id=run_id, evidence_ref=receipt["payload"]["evidence_ref"],
            observed_at=self.observed_at,
            receipt_sha256=hashlib.sha256(__import__("json").dumps(receipt["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest(),
        )


class RecoveryExecutionRecoveryCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = RecoveryExecutionLeaseStore(self.temp.name + "/lease.sqlite3")
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        lease = self.store.acquire(worker_host_id="worker-a", run_id="run-1", now=self.now)
        self.store.quarantine(lease_token=lease["lease_token"], now=self.now + timedelta(seconds=1))
        self.supervisor = FakeSupervisor()
        self.supervisor.observed_at = (self.now + timedelta(seconds=2)).isoformat()
        self.coordinator = RecoveryExecutionRecoveryCoordinator(
            lease_store=self.store, supervisor=self.supervisor,
            worker_host_id="worker-a",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_prepare_collects_receipt_but_never_clears_quarantine(self):
        prepared = self.coordinator.prepare(evidence_ref="host/evidence/run-1")
        self.assertEqual(prepared.run_id, "run-1")
        self.assertEqual(prepared.worker_host_id, "worker-a")
        self.assertEqual(self.store.health()["state"], "quarantined")
        self.assertNotIn("lease_token", prepared.__dict__)
        restored = self.coordinator.load_prepared()
        self.assertEqual(restored, prepared)

    def test_explicit_operator_approval_reverifies_and_clears_exact_quarantine(self):
        prepared = self.coordinator.prepare(evidence_ref="host/evidence/run-1")
        result = self.coordinator.approve_and_clear(
            prepared=prepared, actor_id="operator-1",
            now=self.now + timedelta(seconds=10),
        )
        self.assertEqual(result["state"], "released")
        self.assertEqual(result["operator_actor_id"], "operator-1")
        self.assertFalse(result["automatic_replay_performed"])
        self.assertEqual(self.supervisor.calls, 2)
        self.assertEqual(self.store.health()["state"], "released")
        self.assertEqual(self.store.list_events()[0]["event_type"], "operator_cleared")

    def test_new_coordinator_resumes_persisted_receipt_after_restart(self):
        prepared = self.coordinator.prepare(evidence_ref="host/evidence/run-1")
        restarted = RecoveryExecutionRecoveryCoordinator(
            lease_store=RecoveryExecutionLeaseStore(self.temp.name + "/lease.sqlite3"),
            supervisor=self.supervisor, worker_host_id="worker-a",
        )
        resumed = restarted.load_prepared()
        self.assertEqual(resumed, prepared)
        result = restarted.approve_and_clear(
            actor_id="operator-after-restart", now=self.now + timedelta(seconds=10),
        )
        self.assertEqual(result["state"], "released")
        self.assertEqual(result["operator_actor_id"], "operator-after-restart")

    def test_store_rejects_clearance_without_persisted_preparation(self):
        from automation.recovery_sandbox_termination import VerifiedSandboxTermination
        lease = self.store.quarantined_execution_identity_for_host_supervisor()
        forged = VerifiedSandboxTermination(
            worker_host_id="worker-a",
            lease_token_sha256=hashlib.sha256(lease["lease_token"].encode()).hexdigest(),
            run_id="run-1", evidence_ref="host/evidence/run-1",
            observed_at=self.now.isoformat(), receipt_sha256="b" * 64,
        )
        with self.assertRaisesRegex(ValueError, "persisted_prepared_recovery_evidence_required"):
            self.store.clear_quarantine(actor_id="operator-1", termination_evidence=forged)
        self.assertEqual(self.store.health()["state"], "quarantined")
    def test_clearance_rejects_persisted_receipt_digest_tampering(self):
        self.coordinator.prepare(evidence_ref="host/evidence/run-1")
        import sqlite3
        binding = self.store.quarantined_execution_identity_for_host_supervisor()
        verified = self.supervisor.verify_receipt(
            self.supervisor.receipt, lease_token=binding["lease_token"], run_id=binding["run_id"],
        )
        with closing(sqlite3.connect(self.store.database_path)) as db, db:
            db.execute("DROP TRIGGER recovery_execution_prepared_evidence_no_update")
            db.execute(
                "UPDATE recovery_execution_prepared_evidence SET receipt_sha256=? WHERE run_id=?",
                ("f" * 64, "run-1"),
            )
        with self.assertRaisesRegex(ValueError, "persisted_prepared_recovery_evidence_mismatch"):
            self.store.clear_quarantine(actor_id="operator-1", termination_evidence=verified)
        self.assertEqual(self.store.health()["state"], "quarantined")


    def test_archive_export_is_bounded_token_free_and_integrity_checked(self):
        self.coordinator.prepare(evidence_ref="host/evidence/run-1")
        bundle = self.store.export_prepared_evidence_archive(limit=10)
        self.assertEqual(bundle["record_count"], 1)
        self.assertNotIn(self.supervisor.token, str(bundle))
        self.assertTrue(self.store.verify_prepared_evidence_integrity()["valid"])
        self.assertEqual(bundle["records"][0]["run_id"], "run-1")
        with self.assertRaisesRegex(ValueError, "recovery_archive_export_limit_invalid"):
            self.store.export_prepared_evidence_archive(limit=501)

    def test_quarantined_lease_cannot_be_released_by_holder_token(self):
        binding = self.store.quarantined_execution_identity_for_host_supervisor()
        with self.assertRaisesRegex(RuntimeError, "quarantined_execution_requires_operator_clearance"):
            self.store.release(lease_token=binding["lease_token"])
        self.assertEqual(self.store.health()["state"], "quarantined")

    def test_prepared_evidence_is_immutable(self):
        self.coordinator.prepare(evidence_ref="host/evidence/run-1")
        import sqlite3
        with closing(sqlite3.connect(self.store.database_path)) as db, db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "recovery_prepared_evidence_immutable"):
                db.execute("UPDATE recovery_execution_prepared_evidence SET evidence_ref='tampered' WHERE run_id='run-1'")

    def test_stale_receipt_cannot_clear_quarantine(self):
        prepared = self.coordinator.prepare(evidence_ref="host/evidence/run-1")
        with self.assertRaisesRegex(ValueError, "recovery_termination_receipt_stale"):
            self.coordinator.approve_and_clear(
                prepared=prepared, actor_id="operator-1",
                now=self.now + timedelta(hours=1),
            )
        self.assertEqual(self.store.health()["state"], "quarantined")

    def test_prepared_receipt_cannot_be_reused_for_another_run(self):
        prepared = self.coordinator.prepare(evidence_ref="host/evidence/run-1")
        forged = type(prepared)(
            receipt=prepared.receipt, worker_host_id="worker-a",
            run_id="run-other", evidence_ref=prepared.evidence_ref,
            observed_at=prepared.observed_at,
        )
        with self.assertRaisesRegex(RuntimeError, "prepared_recovery_no_longer_matches_quarantine"):
            self.coordinator.approve_and_clear(
                prepared=forged, actor_id="operator-1",
                now=self.now + timedelta(seconds=10),
            )
        self.assertEqual(self.store.health()["state"], "quarantined")


if __name__ == "__main__":
    unittest.main()
