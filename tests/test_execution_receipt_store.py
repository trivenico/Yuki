import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.sandbox_runtime import SandboxRuntimeError
from evaluation.execution_receipt_store import ExecutionReceiptStore


class ExecutionReceiptStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "receipts.sqlite3"
        self.private_key = Ed25519PrivateKey.generate()
        public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.store = ExecutionReceiptStore(
            self.path, trusted_runner_keys={"runner-key-1": public_key},
        )
        self.now = 1_800_000_000
        self.challenge = self.store.issue(
            owner_id="owner-1", experiment_id="experiment-1", evaluation_run_id="evaluation-run-1",
            candidate_digest="b" * 64, benchmark_digest="c" * 64,
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
            key_id="runner-key-1", candidate_id="candidate-1",
            benchmark_id="benchmark-1", benchmark_version=1, runner_id="runner-1",
            ttl_seconds=60, now_unix=self.now - 5,
        )
        self.claims = {
            "schema_version": 2, "key_id": "runner-key-1",
            "nonce": self.challenge.nonce, "owner_id": "owner-1",
            "experiment_id": "experiment-1", "evaluation_run_id": "evaluation-run-1",
            "candidate_id": "candidate-1",
            "candidate_digest": "b" * 64, "benchmark_id": "benchmark-1",
            "benchmark_version": 1, "benchmark_digest": "c" * 64,
            "runner_id": "runner-1", "runner_version": "1.0",
            "runner_config_digest": "d" * 64, "manifest_digest": "e" * 64,
            "runtime_instance_id": "runtime-1", "status": "succeeded",
            "started_at_unix": self.now - 3, "completed_at_unix": self.now - 2,
            "output_digest": "f" * 64, "metrics_digest": "1" * 64,
        }

    def tearDown(self):
        self.temp.cleanup()

    def signed(self, **changes):
        claims = dict(self.claims, **changes)
        payload = json.dumps(
            claims, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode("ascii")
        return payload, self.private_key.sign(payload)

    def record(self, payload, signature, **changes):
        expected = dict(
            expected_key_id="runner-key-1", expected_nonce=self.challenge.nonce,
            expected_owner_id="owner-1", expected_experiment_id="experiment-1",
            expected_evaluation_run_id="evaluation-run-1", expected_candidate_id="candidate-1", expected_candidate_digest="b" * 64,
            expected_benchmark_id="benchmark-1", expected_benchmark_version=1,
            expected_benchmark_digest="c" * 64, expected_runner_id="runner-1",
            expected_runner_config_digest="d" * 64, expected_manifest_digest="e" * 64,
            now_unix=self.now,
        )
        expected.update(changes)
        return self.store.verify_and_record(
            payload=payload, signature=signature, **expected,
        )

    def test_verifies_raw_signature_and_consumes_nonce_atomically(self):
        payload, signature = self.signed()
        stored = self.record(payload, signature)
        self.assertEqual(stored.owner_id, "owner-1")
        self.assertEqual(stored.evaluation_run_id, "evaluation-run-1")
        self.assertEqual(stored.status, "succeeded")
        self.assertEqual(stored.runner_version, "1.0")
        self.assertEqual(stored.runtime_instance_id, "runtime-1")
        self.assertEqual(stored.started_at_unix, self.now - 3)
        self.assertTrue(self.store.has_successful_receipt(
            owner_id="owner-1", experiment_id="experiment-1",
            candidate_digest="b" * 64, benchmark_digest="c" * 64,
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
        ))
        reopened = ExecutionReceiptStore(
            self.path,
            trusted_runner_keys={"runner-key-1": self.private_key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )},
        )
        with self.assertRaises(SandboxRuntimeError):
            reopened.verify_and_record(
                payload=payload, signature=signature,
                expected_key_id="runner-key-1", expected_nonce=self.challenge.nonce,
                expected_owner_id="owner-1", expected_experiment_id="experiment-1",
                expected_evaluation_run_id="evaluation-run-1", expected_candidate_id="candidate-1", expected_candidate_digest="b" * 64,
                expected_benchmark_id="benchmark-1", expected_benchmark_version=1,
                expected_benchmark_digest="c" * 64, expected_runner_id="runner-1",
                expected_runner_config_digest="d" * 64, expected_manifest_digest="e" * 64,
                now_unix=self.now,
            )

    def test_exact_successful_receipt_lookup_binds_every_identity_field(self):
        payload, signature = self.signed()
        stored = self.record(payload, signature)
        exact = self.store.get_successful_receipt(
            owner_id="owner-1", experiment_id="experiment-1", evaluation_run_id="evaluation-run-1",
            receipt_id=stored.receipt_id, candidate_id="candidate-1",
            candidate_digest="b" * 64, benchmark_id="benchmark-1",
            benchmark_version=1, benchmark_digest="c" * 64,
            runner_id="runner-1", key_id="runner-key-1",
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
        )
        self.assertEqual(exact, stored)
        with self.assertRaises(KeyError):
            self.store.get_successful_receipt(
                owner_id="owner-1", experiment_id="experiment-1", evaluation_run_id="different-run",
                receipt_id=stored.receipt_id, candidate_id="candidate-1",
                candidate_digest="b" * 64, benchmark_id="benchmark-1",
                benchmark_version=1, benchmark_digest="c" * 64,
                runner_id="runner-1", key_id="runner-key-1",
                runner_config_digest="d" * 64, manifest_digest="e" * 64,
            )
        with self.assertRaises(KeyError):
            self.store.get_successful_receipt(
                owner_id="owner-1", experiment_id="experiment-1", evaluation_run_id="evaluation-run-1",
                receipt_id=stored.receipt_id, candidate_id="candidate-1",
                candidate_digest="b" * 64, benchmark_id="benchmark-1",
                benchmark_version=1, benchmark_digest="c" * 64,
                runner_id="runner-other", key_id="runner-key-1",
                runner_config_digest="d" * 64, manifest_digest="e" * 64,
            )
        with self.assertRaises(KeyError):
            self.store.get_successful_receipt(
                owner_id="other-owner", experiment_id="experiment-1", evaluation_run_id="evaluation-run-1",
                receipt_id=stored.receipt_id, candidate_id="candidate-1",
                candidate_digest="b" * 64, benchmark_id="benchmark-1",
                benchmark_version=1, benchmark_digest="c" * 64,
                runner_id="runner-1", key_id="runner-key-1",
                runner_config_digest="d" * 64, manifest_digest="e" * 64,
            )

    def test_evaluation_run_id_is_signed_and_bound_to_challenge(self):
        payload, signature = self.signed(evaluation_run_id="another-run")
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature)
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, expected_evaluation_run_id="another-run")

    def test_rejects_forged_signature_and_untrusted_key_id(self):
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, b"x" * 64)
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, expected_key_id="attacker-key")

    def test_rejects_receipt_that_does_not_match_issued_challenge(self):
        payload, signature = self.signed(candidate_digest="9" * 64)
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, expected_candidate_digest="9" * 64)
        payload, signature = self.signed()
        self.assertEqual(self.record(payload, signature).status, "succeeded")

    def test_expired_nonce_cannot_be_consumed(self):
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, now_unix=self.challenge.expires_at_unix)
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, now_unix=self.now)

    def test_runner_and_key_identity_are_bound_to_challenge(self):
        payload, signature = self.signed(runner_id="runner-other")
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature)
        payload, signature = self.signed(key_id="other-key")
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature)

    def test_legacy_ledger_schema_is_migrated_without_trusting_old_challenges(self):
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TRIGGER verified_execution_receipts_no_update")
            db.execute("DROP TRIGGER verified_execution_receipts_no_delete")
            db.execute("DROP TABLE verified_execution_receipts")
            db.execute("DROP TABLE execution_receipt_challenges")
            db.executescript("""
                CREATE TABLE execution_receipt_challenges (
                    nonce_digest TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    experiment_id TEXT NOT NULL, candidate_digest TEXT NOT NULL,
                    benchmark_digest TEXT NOT NULL, runner_config_digest TEXT NOT NULL,
                    manifest_digest TEXT NOT NULL, issued_at_unix INTEGER NOT NULL,
                    expires_at_unix INTEGER NOT NULL, status TEXT NOT NULL
                );
                CREATE TABLE verified_execution_receipts (
                    receipt_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    experiment_id TEXT NOT NULL, nonce_digest TEXT NOT NULL UNIQUE,
                    payload_digest TEXT NOT NULL, status TEXT NOT NULL,
                    candidate_digest TEXT NOT NULL, benchmark_digest TEXT NOT NULL,
                    runner_id TEXT NOT NULL, runner_config_digest TEXT NOT NULL,
                    manifest_digest TEXT NOT NULL, output_digest TEXT NOT NULL,
                    metrics_digest TEXT NOT NULL, completed_at_unix INTEGER NOT NULL
                );
            """)
        migrated = ExecutionReceiptStore(
            self.path, trusted_runner_keys={"runner-key-1": self.private_key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )},
        )
        with sqlite3.connect(self.path) as db:
            challenge_columns = {row[1] for row in db.execute(
                "PRAGMA table_info(execution_receipt_challenges)"
            )}
            receipt_columns = {row[1] for row in db.execute(
                "PRAGMA table_info(verified_execution_receipts)"
            )}
        self.assertTrue({"key_id", "candidate_id", "benchmark_id", "benchmark_version", "runner_id", "evaluation_run_id"} <= challenge_columns)
        self.assertTrue({"key_id", "candidate_id", "benchmark_id", "benchmark_version", "runner_version", "runtime_instance_id", "started_at_unix", "evaluation_run_id"} <= receipt_columns)
        self.assertIsInstance(migrated, ExecutionReceiptStore)

    def test_receipt_rows_are_immutable(self):
        payload, signature = self.signed()
        stored = self.record(payload, signature)
        with sqlite3.connect(self.path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE verified_execution_receipts SET status='failed' WHERE receipt_id=?",
                    (stored.receipt_id,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "DELETE FROM verified_execution_receipts WHERE receipt_id=?",
                    (stored.receipt_id,),
                )

    def test_failed_status_is_stored_but_not_counted_as_success(self):
        payload, signature = self.signed(status="failed")
        stored = self.record(payload, signature)
        self.assertEqual(stored.status, "failed")
        self.assertFalse(self.store.has_successful_receipt(
            owner_id="owner-1", experiment_id="experiment-1",
            candidate_digest="b" * 64, benchmark_digest="c" * 64,
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
        ))

    def test_consumed_receipt_and_exact_retry_survive_store_restart(self):
        payload, signature = self.signed()
        stored = self.record(payload, signature)
        reopened = ExecutionReceiptStore(
            self.path,
            trusted_runner_keys={"runner-key-1": self.private_key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )},
        )
        recovered = reopened.get_for_nonce(owner_id="owner-1", nonce=self.challenge.nonce)
        self.assertEqual(recovered, stored)
        retried = reopened.verify_existing_retry(
            payload=payload, signature=signature,
            expected_key_id="runner-key-1", expected_nonce=self.challenge.nonce,
            expected_owner_id="owner-1", expected_experiment_id="experiment-1",
            expected_evaluation_run_id="evaluation-run-1",
            expected_candidate_id="candidate-1", expected_candidate_digest="b" * 64,
            expected_benchmark_id="benchmark-1", expected_benchmark_version=1,
            expected_benchmark_digest="c" * 64, expected_runner_id="runner-1",
            expected_runner_config_digest="d" * 64, expected_manifest_digest="e" * 64,
        )
        self.assertEqual(retried.receipt_id, stored.receipt_id)
        self.assertEqual(retried.payload_digest, stored.payload_digest)
        with sqlite3.connect(self.path) as db:
            status = db.execute(
                "SELECT status FROM execution_receipt_challenges WHERE nonce_digest=?",
                (hashlib.sha256(self.challenge.nonce.encode("ascii")).hexdigest(),),
            ).fetchone()[0]
        self.assertEqual(status, "consumed")

    def test_expired_challenge_state_is_durable(self):
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, now_unix=self.challenge.expires_at_unix)
        reopened = ExecutionReceiptStore(
            self.path,
            trusted_runner_keys={"runner-key-1": self.private_key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )},
        )
        with sqlite3.connect(self.path) as db:
            status = db.execute(
                "SELECT status FROM execution_receipt_challenges WHERE nonce_digest=?",
                (hashlib.sha256(self.challenge.nonce.encode("ascii")).hexdigest(),),
            ).fetchone()[0]
        self.assertEqual(status, "expired")

    def test_owner_scoping(self):
        payload, signature = self.signed()
        stored = self.record(payload, signature)
        with self.assertRaises(KeyError):
            self.store.get(owner_id="other-owner", receipt_id=stored.receipt_id)


if __name__ == "__main__":
    unittest.main()
