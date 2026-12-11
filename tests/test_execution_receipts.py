import json
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.sandbox_runtime import SandboxRuntimeError
from evaluation.execution_receipts import verify_execution_receipt


class ExecutionReceiptVerificationTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.now = 1_800_000_000
        self.claims = {
            "schema_version": 1,
            "key_id": "research-runner-key-1",
            "nonce": "a" * 64,
            "owner_id": "owner-1",
            "experiment_id": "experiment-1",
            "candidate_id": "candidate-1",
            "candidate_digest": "b" * 64,
            "benchmark_id": "benchmark-1",
            "benchmark_version": 3,
            "benchmark_digest": "c" * 64,
            "runner_id": "trusted-runner-1",
            "runner_version": "2.1.0",
            "runner_config_digest": "d" * 64,
            "manifest_digest": "e" * 64,
            "runtime_instance_id": "runtime-42",
            "status": "succeeded",
            "started_at_unix": self.now - 20,
            "completed_at_unix": self.now - 10,
            "output_digest": "f" * 64,
            "metrics_digest": "1" * 64,
        }

    def signed(self, claims=None):
        payload = json.dumps(
            self.claims if claims is None else claims,
            sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode("ascii")
        return payload, self.private_key.sign(payload)

    def verify(self, payload, signature, **overrides):
        args = {
            "payload": payload,
            "signature": signature,
            "trusted_public_key": self.public_key,
            "expected_key_id": "research-runner-key-1",
            "expected_nonce": "a" * 64,
            "expected_owner_id": "owner-1",
            "expected_experiment_id": "experiment-1",
            "expected_candidate_id": "candidate-1",
            "expected_candidate_digest": "b" * 64,
            "expected_benchmark_id": "benchmark-1",
            "expected_benchmark_version": 3,
            "expected_benchmark_digest": "c" * 64,
            "expected_runner_id": "trusted-runner-1",
            "expected_runner_config_digest": "d" * 64,
            "expected_manifest_digest": "e" * 64,
            "now_unix": self.now,
        }
        args.update(overrides)
        return verify_execution_receipt(**args)

    def test_accepts_exact_signed_receipt_and_returns_digest_only_provenance(self):
        payload, signature = self.signed()
        result = self.verify(payload, signature)
        self.assertTrue(result.signature_verified)
        self.assertEqual(result.verification_status, "signature_verified")
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(result.experiment_id, "experiment-1")
        self.assertEqual(len(result.payload_digest), 64)

    def test_rejects_invalid_signature_and_wrong_trust_anchor(self):
        payload, _ = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, b"x" * 64)
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, signature, expected_key_id="untrusted-key")

    def test_rejects_mismatched_experiment_candidate_benchmark_and_runner_bindings(self):
        payload, signature = self.signed()
        for field, value in (
            ("expected_nonce", "9" * 64),
            ("expected_owner_id", "other-owner"),
            ("expected_experiment_id", "other-experiment"),
            ("expected_candidate_digest", "9" * 64),
            ("expected_benchmark_digest", "8" * 64),
            ("expected_runner_id", "other-runner"),
            ("expected_runner_config_digest", "7" * 64),
            ("expected_manifest_digest", "6" * 64),
        ):
            with self.subTest(field=field):
                with self.assertRaises(SandboxRuntimeError):
                    self.verify(payload, signature, **{field: value})

    def test_rejects_noncanonical_duplicate_and_unknown_fields(self):
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload + b" ", signature)
        duplicate = payload[:-1] + b',"status":"failed"}'
        duplicate_signature = self.private_key.sign(duplicate)
        with self.assertRaises(SandboxRuntimeError):
            self.verify(duplicate, duplicate_signature)
        claims = dict(self.claims, extra_claim=True)
        payload, signature = self.signed(claims)
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, signature)

    def test_rejects_stale_future_and_overlong_execution_receipts(self):
        claims = dict(self.claims, completed_at_unix=self.now - 400)
        payload, signature = self.signed(claims)
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, signature)
        claims = dict(self.claims, completed_at_unix=self.now + 1)
        payload, signature = self.signed(claims)
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, signature)
        claims = dict(self.claims, started_at_unix=self.now - 5000)
        payload, signature = self.signed(claims)
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, signature)

    def test_rejects_non_string_status_without_leaking_type_error(self):
        claims = dict(self.claims, status=[])
        payload, signature = self.signed(claims)
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, signature)

    def test_failed_execution_is_authentic_but_not_successful(self):
        claims = dict(self.claims, status="failed")
        payload, signature = self.signed(claims)
        result = self.verify(payload, signature)
        self.assertEqual(result.status, "failed")
        self.assertNotEqual(result.status, "succeeded")


if __name__ == "__main__":
    unittest.main()
