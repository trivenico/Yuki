"""Tests for signed recovery sandbox termination receipts."""
import hashlib
import hmac
import json
import unittest
from datetime import datetime, timezone

from automation.recovery_sandbox_termination import RecoverySandboxTerminationVerifier


class RecoverySandboxTerminationTests(unittest.TestCase):
    def setUp(self):
        self.key = b"supervisor-termination-key-material-32-bytes"
        self.token = "lease-token-value-that-is-long-enough-for-test"
        self.payload = {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": "worker-key-v1",
            "worker_host_id": "worker-a",
            "lease_token_sha256": hashlib.sha256(self.token.encode()).hexdigest(),
            "run_id": "run-123", "evidence_ref": "supervisor/logs/123",
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "no_matching_processes": True, "no_matching_containers": True,
        }
        self.verifier = RecoverySandboxTerminationVerifier(
            worker_host_id="worker-a", signing_keys={"worker-key-v1": self.key},
        )

    def receipt(self, payload=None, key=None):
        value = payload or self.payload
        signing_key = key or self.key
        canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return {"payload": value, "signature": hmac.new(signing_key, canonical.encode(), hashlib.sha256).hexdigest()}

    def test_valid_receipt_binds_host_lease_and_run(self):
        verified = self.verifier.verify(self.receipt(), lease_token=self.token, expected_run_id="run-123")
        self.assertEqual(verified.worker_host_id, "worker-a")
        self.assertEqual(verified.run_id, "run-123")
        self.assertEqual(verified.lease_token_sha256, self.payload["lease_token_sha256"])
        self.assertEqual(len(verified.receipt_sha256), 64)

    def test_rejects_forged_receipt_and_mismatched_lease_or_run(self):
        bad = dict(self.payload)
        bad["no_matching_containers"] = False
        forged = self.receipt(bad)
        forged["signature"] = ("0" if forged["signature"][0] != "0" else "1") + forged["signature"][1:]
        with self.assertRaisesRegex(ValueError, "termination_receipt_signature_invalid"):
            self.verifier.verify(forged, lease_token=self.token, expected_run_id="run-123")
        with self.assertRaisesRegex(ValueError, "termination_receipt_lease_binding_mismatch"):
            self.verifier.verify(self.receipt(), lease_token="different-token", expected_run_id="run-123")
        with self.assertRaisesRegex(ValueError, "termination_receipt_run_binding_mismatch"):
            self.verifier.verify(self.receipt(), lease_token=self.token, expected_run_id="other-run")

    def test_requires_both_process_and_container_absence(self):
        payload = dict(self.payload)
        payload["no_matching_processes"] = False
        receipt = self.receipt(payload)
        with self.assertRaisesRegex(ValueError, "termination_not_confirmed"):
            self.verifier.verify(receipt, lease_token=self.token, expected_run_id="run-123")

    def test_rejects_unknown_signer_and_malformed_receipt(self):
        payload = dict(self.payload)
        payload["key_id"] = "unknown-key"
        with self.assertRaisesRegex(ValueError, "termination_receipt_signer_unknown"):
            self.verifier.verify(self.receipt(payload), lease_token=self.token, expected_run_id="run-123")
        with self.assertRaisesRegex(ValueError, "termination_receipt_shape_invalid"):
            self.verifier.verify({}, lease_token=self.token, expected_run_id="run-123")


if __name__ == "__main__":
    unittest.main()
