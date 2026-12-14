import json
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from evaluation.execution_receipt_store import ExecutionReceiptStore
from evaluation.execution_receipts import verify_execution_receipt


class VerifiedExecutionReceiptTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.challenge_values = {
            "owner_id": "owner-1",
            "experiment_id": "experiment-1",
            "evaluation_run_id": "run-1",
            "candidate_id": "candidate-1",
            "candidate_digest": "a" * 64,
            "benchmark_id": "benchmark-1",
            "benchmark_version": 1,
            "benchmark_digest": "b" * 64,
            "runner_id": "runner-1",
            "runner_config_digest": "c" * 64,
            "manifest_digest": "d" * 64,
            "key_id": "runner-key-1",
        }

    def signed_payload(self, nonce):
        value = {
            "schema": "yuki.verified-execution-receipt.v1",
            "nonce": nonce,
            **self.challenge_values,
            "runner_version": "runner/1",
            "runtime_instance_id": "runtime-1",
            "started_at_unix": 1001,
            "output_digest": "e" * 64,
            "metrics_digest": "f" * 64,
            "completed_at_unix": 1002,
            "status": "succeeded",
        }
        payload = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
        return payload, self.private_key.sign(payload)

    def expected_arguments(self, nonce):
        return {
            "expected_key_id": self.challenge_values["key_id"],
            "expected_nonce": nonce,
            "expected_owner_id": self.challenge_values["owner_id"],
            "expected_experiment_id": self.challenge_values["experiment_id"],
            "expected_evaluation_run_id": self.challenge_values["evaluation_run_id"],
            "expected_candidate_id": self.challenge_values["candidate_id"],
            "expected_candidate_digest": self.challenge_values["candidate_digest"],
            "expected_benchmark_id": self.challenge_values["benchmark_id"],
            "expected_benchmark_version": self.challenge_values["benchmark_version"],
            "expected_benchmark_digest": self.challenge_values["benchmark_digest"],
            "expected_runner_id": self.challenge_values["runner_id"],
            "expected_runner_config_digest": self.challenge_values["runner_config_digest"],
            "expected_manifest_digest": self.challenge_values["manifest_digest"],
            "now_unix": 1003,
        }

    def test_verifies_exact_canonical_signed_receipt(self):
        payload, signature = self.signed_payload("1" * 64)
        receipt = verify_execution_receipt(
            payload=payload, signature=signature,
            trusted_public_key=self.public_key,
            **self.expected_arguments("1" * 64),
        )
        self.assertTrue(receipt.signature_verified)
        self.assertEqual(receipt.verification_status, "signature_verified")
        self.assertEqual(receipt.payload_digest, __import__("hashlib").sha256(payload).hexdigest())

    def test_rejects_tampering_wrong_key_and_noncanonical_payload(self):
        payload, signature = self.signed_payload("2" * 64)
        args = self.expected_arguments("2" * 64)
        with self.assertRaisesRegex(ValueError, "signature"):
            verify_execution_receipt(
                payload=payload + b" ", signature=signature,
                trusted_public_key=self.public_key, **args,
            )
        other_key = Ed25519PrivateKey.generate().public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        with self.assertRaisesRegex(ValueError, "signature"):
            verify_execution_receipt(
                payload=payload, signature=signature,
                trusted_public_key=other_key, **args,
            )

    def test_rejects_duplicate_json_keys_before_signature_acceptance(self):
        payload = b'{"schema":"yuki.verified-execution-receipt.v1","schema":"attacker"}'
        with self.assertRaisesRegex(ValueError, "JSON"):
            verify_execution_receipt(
                payload=payload, signature=b"x" * 64,
                trusted_public_key=self.public_key,
                **self.expected_arguments("3" * 64),
            )

    def test_nonce_is_single_use_and_receipt_is_exactly_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ExecutionReceiptStore(
                Path(directory) / "receipts.sqlite3",
                trusted_runner_keys={"runner-key-1": self.public_key},
            )
            challenge = store.issue(
                owner_id=self.challenge_values["owner_id"],
                experiment_id=self.challenge_values["experiment_id"],
                evaluation_run_id=self.challenge_values["evaluation_run_id"],
                candidate_digest=self.challenge_values["candidate_digest"],
                benchmark_digest=self.challenge_values["benchmark_digest"],
                runner_config_digest=self.challenge_values["runner_config_digest"],
                manifest_digest=self.challenge_values["manifest_digest"],
                key_id=self.challenge_values["key_id"],
                candidate_id=self.challenge_values["candidate_id"],
                benchmark_id=self.challenge_values["benchmark_id"],
                benchmark_version=self.challenge_values["benchmark_version"],
                runner_id=self.challenge_values["runner_id"],
                ttl_seconds=300,
                now_unix=1000,
            )
            payload, signature = self.signed_payload(challenge.nonce)
            receipt = store.verify_and_record(
                payload=payload, signature=signature,
                expected_key_id=self.challenge_values["key_id"],
                **self.expected_arguments(challenge.nonce),
            )
            self.assertEqual(receipt.status, "succeeded")
            self.assertEqual(receipt.owner_id, "owner-1")
            self.assertEqual(
                store.get_successful_receipt(
                    owner_id="owner-1", experiment_id="experiment-1",
                    evaluation_run_id="run-1", receipt_id=receipt.receipt_id,
                    candidate_id="candidate-1", candidate_digest="a" * 64,
                    benchmark_id="benchmark-1", benchmark_version=1,
                    benchmark_digest="b" * 64, runner_id="runner-1",
                    key_id="runner-key-1", runner_config_digest="c" * 64,
                    manifest_digest="d" * 64,
                ),
                receipt,
            )
            with self.assertRaisesRegex(Exception, "nonce"):
                store.verify_and_record(
                    payload=payload, signature=signature,
                    expected_key_id=self.challenge_values["key_id"],
                    **self.expected_arguments(challenge.nonce),
                )


if __name__ == "__main__":
    unittest.main()
