"""Security tests for durable, signed, single-use erasure receipts."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES
from core.account_erasure_receipts import (
    ReceiptConfigurationError,
    StageEvidenceReceiptStore,
)


class StageEvidenceReceiptStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "receipts.sqlite3"
        self.now = [1_800_000_000]
        self.store = StageEvidenceReceiptStore(
            self.path,
            keys={"key-v1": b"a" * 32},
            active_key_id="key-v1",
            issuer="yuki-erasure-host",
            audience="yuki-account-erasure-ledger",
            clock=lambda: self.now[0],
        )
        self.claims = {
            "owner_id": "owner-1",
            "request_id": "request-1",
            "stage_name": "session_revocation",
            "worker_id": "worker-1",
            "lease_token_sha256": "a" * 64,
            "attempt": 1,
            "adapter_version": "session-adapter-v1",
        }

    def test_receipt_is_durable_and_consumed_once(self):
        ref = self.store.issue(self.claims)
        reopened = StageEvidenceReceiptStore(
            self.path,
            keys={"key-v1": b"a" * 32},
            active_key_id="key-v1",
            issuer="yuki-erasure-host",
            audience="yuki-account-erasure-ledger",
            clock=lambda: self.now[0],
        )
        self.assertTrue(reopened.verify_and_consume(ref, self.claims))
        self.assertFalse(reopened.verify_and_consume(ref, self.claims))

    def test_claim_mismatch_does_not_consume_receipt(self):
        ref = self.store.issue(self.claims)
        wrong = dict(self.claims, owner_id="another-owner")
        self.assertFalse(self.store.verify_and_consume(ref, wrong))
        self.assertTrue(self.store.verify_and_consume(ref, self.claims))

    def test_expired_receipt_is_rejected(self):
        ref = self.store.issue(self.claims, ttl_seconds=2)
        self.now[0] += 2
        self.assertFalse(self.store.verify_and_consume(ref, self.claims))

    def test_wrong_audience_and_missing_rotation_key_fail_closed(self):
        ref = self.store.issue(self.claims)
        wrong_audience = StageEvidenceReceiptStore(
            self.path,
            keys={"key-v1": b"a" * 32},
            active_key_id="key-v1",
            issuer="yuki-erasure-host",
            audience="different-ledger",
            clock=lambda: self.now[0],
        )
        self.assertFalse(wrong_audience.verify_and_consume(ref, self.claims))
        no_old_key = StageEvidenceReceiptStore(
            self.path,
            keys={"key-v2": b"b" * 32},
            active_key_id="key-v2",
            issuer="yuki-erasure-host",
            audience="yuki-account-erasure-ledger",
            clock=lambda: self.now[0],
        )
        self.assertFalse(no_old_key.verify_and_consume(ref, self.claims))

    def test_old_signing_key_remains_verifiable_during_rotation(self):
        ref = self.store.issue(self.claims)
        rotated = StageEvidenceReceiptStore(
            self.path,
            keys={"key-v1": b"a" * 32, "key-v2": b"b" * 32},
            active_key_id="key-v2",
            issuer="yuki-erasure-host",
            audience="yuki-account-erasure-ledger",
            clock=lambda: self.now[0],
        )
        self.assertTrue(rotated.verify_and_consume(ref, self.claims))

    def test_concurrent_consumers_cannot_replay_one_receipt(self):
        ref = self.store.issue(self.claims)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(
                lambda _index: self.store.verify_and_consume(ref, self.claims),
                range(2),
            ))
        self.assertEqual(sorted(outcomes), [False, True])

    def test_malformed_persisted_payload_fails_closed(self):
        ref = self.store.issue(self.claims)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "UPDATE stage_evidence_receipts SET payload_json=? WHERE evidence_ref=?",
                ("[]", ref),
            )
            db.commit()
        self.assertFalse(self.store.verify_and_consume(ref, self.claims))

    def test_deeply_nested_claims_fail_with_validation_error(self):
        claims = {"owner_id": "owner-1"}
        nested = []
        cursor = nested
        for _ in range(1200):
            child = []
            cursor.append(child)
            cursor = child
        claims["nested"] = nested
        with self.assertRaisesRegex(ReceiptConfigurationError, "receipt_claims_invalid"):
            self.store.issue(claims)

    def test_configuration_rejects_short_keys_and_unbounded_ttl(self):
        with self.assertRaises(ReceiptConfigurationError):
            StageEvidenceReceiptStore(
                self.path, keys={"weak": b"short"}, active_key_id="weak",
                issuer="issuer", audience="audience",
            )
        with self.assertRaises(ReceiptConfigurationError):
            self.store.issue(self.claims, ttl_seconds=3601)

    def test_receipt_store_composes_with_account_erasure_ledger(self):
        ledger = AccountErasureLedger(
            Path(self.directory.name) / "ledger.sqlite3",
            stage_evidence_verifier=self.store,
        )
        request = ledger.create_request(
            owner_id="owner-1", idempotency_key="erase-1",
            actor_id="owner-1", policy_version="policy-v1",
        )
        stage = ERASURE_STAGES[0]
        claim = ledger.claim_stage(
            owner_id="owner-1", request_id=request["request_id"],
            stage_name=stage, worker_id="worker-1",
        )
        receipt_claims = {
            "owner_id": "owner-1",
            "request_id": request["request_id"],
            "stage_name": stage,
            "worker_id": "worker-1",
            "lease_token_sha256": hashlib.sha256(
                claim["lease_token"].encode("utf-8")
            ).hexdigest(),
            "attempt": 1,
            "adapter_version": "session-adapter-v1",
        }
        ref = self.store.issue(receipt_claims)
        completed = ledger.complete_stage(
            owner_id="owner-1", request_id=request["request_id"],
            stage_name=stage, worker_id="worker-1",
            lease_token=claim["lease_token"],
            adapter_version="session-adapter-v1", evidence_ref=ref,
        )
        self.assertEqual(completed["status"], "completed")


if __name__ == "__main__":
    unittest.main()
