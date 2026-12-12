import base64
import hashlib
import json
import unittest
from datetime import datetime, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.approval_recovery import ApprovalRecoveryCandidate
from core.mcp_provider_receipts import Ed25519MCPProviderReceiptVerifier


class Ed25519MCPProviderReceiptVerifierTests(unittest.TestCase):
    def setUp(self):
        self.provider_id = "provider-a"
        self.account_id = "account-42"
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        self.execution_id = "a" * 64
        self.call_id = "mcp_call_1"
        self.payload_hash = "b" * 64
        tool_hash = hashlib.sha256(b"read_profile").hexdigest()
        scope_hash = hashlib.sha256(json.dumps(
            [self.provider_id, self.account_id], separators=(",", ":"),
        ).encode()).hexdigest()[:32]
        self.candidate = ApprovalRecoveryCandidate(
            pending_id_hash="c" * 64, actor_hash="d" * 64,
            skill_id=f"mcp:{tool_hash}:{scope_hash}", started_event_id=7,
            started_at=datetime.now(timezone.utc).isoformat(), status="outcome_unknown",
            execution_id=self.execution_id, call_id=self.call_id, payload_hash=self.payload_hash,
        )
        self.used_receipts = {}
        def replay_guard(provider_id, account_id, receipt_id, execution_id, call_id):
            identity = (provider_id, account_id, receipt_id)
            execution = (execution_id, call_id)
            existing = self.used_receipts.get(identity)
            if existing is not None:
                return existing == execution
            self.used_receipts[identity] = execution
            return True
        self.verifier = Ed25519MCPProviderReceiptVerifier({
            (self.provider_id, self.account_id): self.public_key,
        }, replay_guard=replay_guard)

    def _receipt(self, **overrides):
        claims = {
            "provider_id": self.provider_id, "account_id": self.account_id,
            "receipt_id": "receipt-001", "execution_id": self.execution_id,
            "call_id": self.call_id, "tool_hash": hashlib.sha256(b"read_profile").hexdigest(),
            "payload_hash": self.payload_hash, "outcome": "executed",
            "issued_at": datetime.now(timezone.utc).isoformat(),
        }
        claims.update(overrides)
        canonical = json.dumps(claims, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        signature = base64.urlsafe_b64encode(self.private_key.sign(canonical)).decode().rstrip("=")
        return json.dumps({"claims": claims, "signature": signature})

    def test_valid_provider_signature_and_exact_execution_binding(self):
        verified = self.verifier(self.candidate, "executed", self._receipt())
        self.assertEqual(verified["provider_id"], self.provider_id)
        self.assertEqual(verified["account_id"], self.account_id)
        self.assertEqual(verified["receipt_id"], "receipt-001")
        self.assertEqual(verified["outcome"], "executed")

    def test_tampered_claims_fail_signature_verification(self):
        receipt = json.loads(self._receipt())
        receipt["claims"]["receipt_id"] = "forged-receipt"
        with self.assertRaises(PermissionError):
            self.verifier(self.candidate, "executed", json.dumps(receipt))

    def test_wrong_account_scope_is_rejected(self):
        receipt = self._receipt(account_id="account-other")
        with self.assertRaises(PermissionError):
            self.verifier(self.candidate, "executed", receipt)

    def test_wrong_call_or_payload_binding_is_rejected(self):
        with self.assertRaises(PermissionError):
            self.verifier(self.candidate, "executed", self._receipt(call_id="mcp_other_call"))
        with self.assertRaises(PermissionError):
            self.verifier(self.candidate, "executed", self._receipt(payload_hash="e" * 64))

    def test_future_receipt_timestamp_is_rejected(self):
        from datetime import timedelta
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        with self.assertRaises(PermissionError):
            self.verifier(self.candidate, "executed", self._receipt(issued_at=future))

    def test_same_receipt_is_idempotent_for_same_execution(self):
        receipt = self._receipt()
        self.verifier(self.candidate, "executed", receipt)
        verified_again = self.verifier(self.candidate, "executed", receipt)
        self.assertEqual(verified_again["receipt_id"], "receipt-001")

    def test_expired_receipt_is_rejected(self):
        from datetime import timedelta
        expired = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        with self.assertRaises(PermissionError):
            self.verifier(self.candidate, "executed", self._receipt(issued_at=expired))
    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaises(ValueError):
            self.verifier(self.candidate, "executed", '{"claims":{},"claims":{},"signature":"x"}')


if __name__ == "__main__":
    unittest.main()