"""Additional trust-boundary regression tests for erasure stage receipts.

The main ledger tests cover its state machine. This file documents the
fail-closed host integration contract without pretending a test verifier is
suitable for production.
"""
import tempfile
import unittest
from pathlib import Path

from core.account_erasure_ledger import (
    AccountErasureLedger,
    ERASURE_STAGES,
    ErasureConflict,
)


class _ReplayVerifier:
    def __init__(self):
        self.used = set()
        self.calls = []

    def verify_and_consume(self, evidence_ref, claims):
        self.calls.append((evidence_ref, dict(claims)))
        if evidence_ref in self.used:
            return False
        self.used.add(evidence_ref)
        return True


class ErasureReceiptBoundaryTests(unittest.TestCase):
    def test_unconfigured_verifier_cannot_complete_a_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = AccountErasureLedger(Path(directory) / "ledger.sqlite3")
            request = ledger.create_request(
                owner_id="owner", idempotency_key="erase-1",
                actor_id="owner", policy_version="v1",
            )
            claim = ledger.claim_stage(
                owner_id="owner", request_id=request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker",
            )
            with self.assertRaisesRegex(
                ErasureConflict, "trusted_stage_evidence_verifier_unavailable"
            ):
                ledger.complete_stage(
                    owner_id="owner", request_id=request["request_id"],
                    stage_name=ERASURE_STAGES[0], worker_id="worker",
                    lease_token=claim["lease_token"], adapter_version="v1",
                    evidence_ref="not-proof",
                )

    def test_receipt_claims_bind_owner_stage_worker_attempt_and_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            verifier = _ReplayVerifier()
            ledger = AccountErasureLedger(
                Path(directory) / "ledger.sqlite3",
                stage_evidence_verifier=verifier,
            )
            request = ledger.create_request(
                owner_id="owner", idempotency_key="erase-2",
                actor_id="owner", policy_version="v1",
            )
            claim = ledger.claim_stage(
                owner_id="owner", request_id=request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker",
            )
            ledger.complete_stage(
                owner_id="owner", request_id=request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker",
                lease_token=claim["lease_token"], adapter_version="adapter-v2",
                evidence_ref="receipt-1",
            )
            evidence_ref, claims = verifier.calls[0]
            self.assertEqual(evidence_ref, "receipt-1")
            self.assertEqual(claims["owner_id"], "owner")
            self.assertEqual(claims["request_id"], request["request_id"])
            self.assertEqual(claims["stage_name"], ERASURE_STAGES[0])
            self.assertEqual(claims["worker_id"], "worker")
            self.assertEqual(claims["attempt"], 1)
            self.assertEqual(claims["adapter_version"], "adapter-v2")
            self.assertEqual(len(claims["lease_token_sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
