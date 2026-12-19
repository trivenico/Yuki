import tempfile
import unittest
from pathlib import Path

from core.account_erasure_ledger import (
    AccountErasureLedger,
    ERASURE_STAGES,
    ErasureConflict,
    ErasureNotFound,
    ErasureValidationError,
)


class AccountErasureLedgerTests(unittest.TestCase):
    def test_erasure_stage_order_places_provider_revocation_before_key_destruction(self):
        self.assertEqual(ERASURE_STAGES[5:10], (
            "knowledge", "credentials", "device_credentials", "encryption_keys", "exports",
        ))
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.ledger = AccountErasureLedger(Path(self.tempdir.name) / "erasure.sqlite3")
        self.owner = "owner-a"
        self.other = "owner-b"
        self.request = self.ledger.create_request(
            owner_id=self.owner, idempotency_key="delete-account-1",
            actor_id=self.owner, policy_version="privacy-v1",
        )

    def tearDown(self):
        self.tempdir.cleanup()

    @staticmethod
    def _verify_worker_fence(evidence_ref, claims):
        required = {"owner_id", "request_id", "stage_name", "worker_id",
                    "lease_token_sha256", "attempt"}
        return (evidence_ref.startswith("supervisor-proof:")
                and set(claims) == required
                and len(claims["lease_token_sha256"]) == 64
                and claims["attempt"] >= 1)

    def _claim_first(self):
        return self.ledger.claim_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a",
        )

    def test_request_status_never_exposes_worker_lease_secrets(self):
        claim = self._claim_first()
        stage = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )["stages"][0]
        self.assertEqual(stage["status"], "running")
        for secret_field in ("lease_owner", "lease_token", "lease_expires_at"):
            self.assertNotIn(secret_field, stage)
        self.assertTrue(claim["lease_token"])

    def test_owner_data_access_guard_rejects_existing_erasure_tombstone(self):
        from core.account_erasure_ledger import ErasureConflict
        with self.assertRaisesRegex(ErasureConflict, "owner_erasure_tombstone"):
            with self.ledger.owner_data_access_guard(owner_id=self.owner):
                self.fail("tombstoned owner must not enter backup/restore guard")
        with self.ledger.owner_data_access_guard(owner_id=self.other):
            self.assertFalse(self.ledger.is_owner_erasure_tombstoned(owner_id=self.other))

    def test_owner_erasure_request_is_a_permanent_restore_tombstone(self):
        self.assertTrue(self.ledger.is_owner_erasure_tombstoned(owner_id=self.owner))
        self.assertFalse(self.ledger.is_owner_erasure_tombstoned(owner_id=self.other))
        claim = self._claim_first()
        self.ledger.fail_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a",
            lease_token=claim["lease_token"], reason_code="provider_unavailable",
        )
        # A failed or partially blocked erasure still forbids restoring stale backups.
        self.assertTrue(self.ledger.is_owner_erasure_tombstoned(owner_id=self.owner))

    def test_request_creation_is_idempotent_and_freezes_policy(self):
        replay = self.ledger.create_request(
            owner_id=self.owner, idempotency_key="delete-account-1",
            actor_id=self.owner, policy_version="privacy-v2",
        )
        self.assertEqual(replay["request_id"], self.request["request_id"])
        self.assertEqual(replay["policy_version"], "privacy-v1")
        with self.assertRaises(ErasureConflict):
            self.ledger.create_request(
                owner_id=self.owner, idempotency_key="delete-account-1",
                actor_id="different-actor", policy_version="privacy-v1",
            )

    def test_recovery_token_digest_resolves_only_its_erasure_request(self):
        digest = "a" * 64
        request = self.ledger.create_request(
            owner_id=self.owner, idempotency_key="delete-with-recovery",
            actor_id=self.owner, policy_version="privacy-v1",
            recovery_token_hash=digest,
        )
        found = self.ledger.list_recovery_requests(recovery_token_hash=digest)
        self.assertEqual([item["request_id"] for item in found], [request["request_id"]])
        self.assertNotIn("recovery_token_hash", str(found))
        self.assertEqual(
            self.ledger.list_recovery_requests(recovery_token_hash="b" * 64),
            [],
        )
        with self.assertRaises(ErasureConflict):
            self.ledger.create_request(
                owner_id=self.owner, idempotency_key="delete-with-recovery",
                actor_id=self.owner, policy_version="privacy-v1",
                recovery_token_hash="b" * 64,
            )

    def test_recovery_token_digest_is_strictly_validated(self):
        with self.assertRaises(ValueError):
            self.ledger.list_recovery_requests(recovery_token_hash="not-a-digest")

    def test_requests_are_owner_scoped(self):
        with self.assertRaises(ErasureNotFound):
            self.ledger.get_request(
                owner_id=self.other, request_id=self.request["request_id"],
            )
        with self.assertRaises(ErasureNotFound):
            self.ledger.claim_stage(
                owner_id=self.other, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-b",
            )

    def test_foreign_owner_cannot_complete_or_fail_an_owned_stage(self):
        claim = self._claim_first()
        with self.assertRaises(ErasureConflict):
            self.ledger.complete_stage(
                owner_id=self.other, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-a",
                lease_token=claim["lease_token"], adapter_version="v1",
                evidence_ref="audit://foreign-owner",
            )
        with self.assertRaises(ErasureConflict):
            self.ledger.fail_stage(
                owner_id=self.other, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-a",
                lease_token=claim["lease_token"], reason_code="foreign_owner",
            )
        self.assertEqual(self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )["stages"][0]["status"], "running")

    def test_stage_order_is_enforced(self):
        with self.assertRaisesRegex(ErasureConflict, "prior_erasure_stage_incomplete"):
            self.ledger.claim_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[1], worker_id="worker-a",
            )

    def test_stage_completion_requires_current_unexpired_lease_and_evidence(self):
        claim = self._claim_first()
        with self.assertRaises(ErasureConflict):
            self.ledger.complete_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="other-worker",
                lease_token=claim["lease_token"], adapter_version="v1",
                evidence_ref="evidence://revocation/1",
            )
        result = self.ledger.complete_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a",
            lease_token=claim["lease_token"], adapter_version="sessions-v1",
            evidence_ref="audit://erasure/session-revocation/1",
        )
        self.assertEqual(result["status"], "completed")
        status = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )
        self.assertEqual(status["stages"][0]["evidence_ref"],
                         "audit://erasure/session-revocation/1")
        self.assertEqual(status["status"], "in_progress")

    def test_expired_lease_is_not_stolen_without_worker_fence(self):
        claim = self.ledger.claim_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a", lease_seconds=10,
        )
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )
        with self.assertRaisesRegex(ErasureConflict, "stage_lease_requires_explicit_worker_fence"):
            self.ledger.claim_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-b",
            )
        with self.assertRaisesRegex(ErasureValidationError, "worker_fence_evidence_ref_invalid"):
            self.ledger.reclaim_expired_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], new_worker_id="worker-b",
                worker_fence_verifier=self._verify_worker_fence,
                worker_fence=lambda _worker, _token: "",
            )
        self.assertTrue(claim["lease_token"])

    def test_expired_lease_reclaim_requires_supervisor_proof_and_fences_old_worker(self):
        claim = self.ledger.claim_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a", lease_seconds=10,
        )
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )
        observed = []
        replacement = self.ledger.reclaim_expired_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], new_worker_id="worker-b",
            worker_fence_verifier=self._verify_worker_fence,
                worker_fence=lambda worker, token: observed.append((worker, token)) or "supervisor-proof:42",
        )
        self.assertEqual(observed, [("worker-a", claim["lease_token"])])
        self.assertNotEqual(replacement["lease_token"], claim["lease_token"])
        stage = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )["stages"][0]
        self.assertEqual(stage["lease_fence_evidence_ref"], "supervisor-proof:42")
        with self.assertRaises(ErasureConflict):
            self.ledger.complete_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-a",
                lease_token=claim["lease_token"], adapter_version="v1",
                evidence_ref="audit://stale",
            )

    def test_foreign_owner_cannot_trigger_replacement_worker_fence(self):
        claim = self.ledger.claim_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a", lease_seconds=10,
        )
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 "
                "WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )
        replacement = self.ledger.reclaim_expired_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], new_worker_id="worker-b",
            worker_fence_verifier=self._verify_worker_fence,
                worker_fence=lambda _worker, _token: "supervisor-proof:original-stopped",
        )
        called = []
        with self.assertRaises(ErasureConflict):
            self.ledger.release_reclaimed_stage_for_retry(
                owner_id=self.other, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-b",
                lease_token=replacement["lease_token"],
                worker_fence_verifier=self._verify_worker_fence,
                worker_fence=lambda worker, token: called.append((worker, token))
                    or "supervisor-proof:should-not-run",
            )
        self.assertEqual(called, [])
        state = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )
        self.assertEqual(state["stages"][0]["status"], "running")
        self.assertEqual(
            state["stages"][0]["lease_fence_evidence_ref"],
            "supervisor-proof:original-stopped",
        )

    def test_reclaimed_lease_can_be_released_for_coordinator_retry(self):
        claim = self.ledger.claim_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a", lease_seconds=10,
        )
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )
        replacement = self.ledger.reclaim_expired_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], new_worker_id="worker-b",
            worker_fence_verifier=self._verify_worker_fence,
                worker_fence=lambda _worker, _token: "supervisor-proof:retry-42",
        )
        stopped = []
        released = self.ledger.release_reclaimed_stage_for_retry(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-b",
            lease_token=replacement["lease_token"],
            worker_fence_verifier=self._verify_worker_fence,
                worker_fence=lambda worker, token: stopped.append((worker, token)) or "supervisor-proof:worker-b-stopped",
        )
        self.assertEqual(stopped, [("worker-b", replacement["lease_token"])])
        self.assertTrue(released["retryable"])
        state = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )
        self.assertEqual(state["stages"][0]["status"], "failed")
        self.assertEqual(state["stages"][0]["reason_code"], "worker_reclaimed_retry")
        self.assertEqual(
            state["stages"][0]["lease_fence_evidence_ref"],
            "supervisor-proof:worker-b-stopped",
        )
        retry = self.ledger.claim_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-c",
        )
        self.assertNotEqual(retry["lease_token"], claim["lease_token"])

    def test_reclaimed_retry_requires_valid_replacement_worker_fence_proof(self):
        claim = self.ledger.claim_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a", lease_seconds=10,
        )
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )
        replacement = self.ledger.reclaim_expired_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], new_worker_id="worker-b",
            worker_fence_verifier=self._verify_worker_fence,
                worker_fence=lambda _worker, _token: "supervisor-proof:original-stopped",
        )

        with self.assertRaises(ErasureValidationError):
            self.ledger.release_reclaimed_stage_for_retry(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-b",
                lease_token=replacement["lease_token"],
                worker_fence_verifier=self._verify_worker_fence,
                worker_fence=lambda _worker, _token: "",
            )

        state = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )
        self.assertEqual(state["stages"][0]["status"], "running")
        self.assertEqual(
            state["stages"][0]["lease_fence_evidence_ref"],
            "supervisor-proof:original-stopped",
        )

    def test_reclaim_rejects_unverified_or_mismatched_worker_fence_receipt(self):
        claim = self._claim_first()
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )
        observed = []
        with self.assertRaisesRegex(ErasureConflict, "worker_fence_receipt_invalid"):
            self.ledger.reclaim_expired_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], new_worker_id="worker-b",
                worker_fence=lambda worker, token: "supervisor-proof:bad-binding",
                worker_fence_verifier=lambda ref, claims: observed.append((ref, claims)) or False,
            )
        self.assertEqual(observed[0][1]["owner_id"], self.owner)
        self.assertEqual(observed[0][1]["request_id"], self.request["request_id"])
        self.assertEqual(observed[0][1]["stage_name"], ERASURE_STAGES[0])
        self.assertEqual(observed[0][1]["worker_id"], "worker-a")
        self.assertNotIn("lease_token", observed[0][1])
        self.assertEqual(observed[0][1]["attempt"], 1)
        self.assertEqual(len(observed[0][1]["lease_token_sha256"]), 64)
        stage = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )["stages"][0]
        self.assertEqual(stage["status"], "running")
        self.assertEqual(stage["attempts"], 1)
        self.assertTrue(claim["lease_token"])

    def test_worker_fence_receipt_cannot_be_replayed_for_replacement_release(self):
        self._claim_first()
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )

        consumed = set()
        def consume_once(evidence_ref, claims):
            if evidence_ref in consumed:
                return False
            consumed.add(evidence_ref)
            return self._verify_worker_fence(evidence_ref, claims)

        replacement = self.ledger.reclaim_expired_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], new_worker_id="worker-b",
            worker_fence=lambda _worker, _token: "supervisor-proof:single-use",
            worker_fence_verifier=consume_once,
        )
        with self.assertRaisesRegex(ErasureConflict, "worker_fence_receipt_invalid"):
            self.ledger.release_reclaimed_stage_for_retry(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-b",
                lease_token=replacement["lease_token"],
                worker_fence=lambda _worker, _token: "supervisor-proof:single-use",
                worker_fence_verifier=consume_once,
            )
        stage = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )["stages"][0]
        self.assertEqual(stage["status"], "running")
        self.assertEqual(stage["lease_fence_evidence_ref"], "supervisor-proof:single-use")

    def test_reclaim_verifier_exception_leaves_original_lease_untouched(self):
        self._claim_first()
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )
        def unavailable(_ref, _claims):
            raise RuntimeError("trusted_fence_verifier_unavailable")
        with self.assertRaisesRegex(RuntimeError, "trusted_fence_verifier_unavailable"):
            self.ledger.reclaim_expired_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], new_worker_id="worker-b",
                worker_fence=lambda _worker, _token: "supervisor-proof:ref",
                worker_fence_verifier=unavailable,
            )
        stage = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )["stages"][0]
        self.assertEqual(stage["status"], "running")
        self.assertEqual(stage["attempts"], 1)

    def test_replacement_worker_cannot_be_released_when_verifier_rejects_receipt(self):
        self._claim_first()
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )
        replacement = self.ledger.reclaim_expired_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], new_worker_id="worker-b",
            worker_fence=lambda _worker, _token: "supervisor-proof:original",
            worker_fence_verifier=self._verify_worker_fence,
        )
        with self.assertRaisesRegex(ErasureConflict, "worker_fence_receipt_invalid"):
            self.ledger.release_reclaimed_stage_for_retry(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-b",
                lease_token=replacement["lease_token"],
                worker_fence=lambda _worker, _token: "supervisor-proof:replacement",
                worker_fence_verifier=lambda _ref, _claims: False,
            )
        stage = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )["stages"][0]
        self.assertEqual(stage["status"], "running")
        self.assertEqual(stage["lease_fence_evidence_ref"], "supervisor-proof:original")
        with self.ledger._connect() as db:
            lease = db.execute(
                "SELECT lease_owner, lease_token FROM account_erasure_stages WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            ).fetchone()
        self.assertEqual(lease["lease_owner"], "worker-b")
        self.assertTrue(lease["lease_token"])

    def test_expired_worker_cannot_mark_stage_failed(self):
        claim = self.ledger.claim_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a", lease_seconds=10,
        )
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE account_erasure_stages SET lease_expires_at=0 WHERE request_id=? AND stage_name=?",
                (self.request["request_id"], ERASURE_STAGES[0]),
            )
        with self.assertRaises(ErasureConflict):
            self.ledger.fail_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[0], worker_id="worker-a",
                lease_token=claim["lease_token"], reason_code="late_failure",
            )
        self.assertEqual(self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )["stages"][0]["status"], "running")

    def test_failure_is_visible_and_retryable_but_not_success(self):
        claim = self._claim_first()
        failed = self.ledger.fail_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a",
            lease_token=claim["lease_token"], reason_code="provider_unavailable",
        )
        self.assertEqual(failed["request_status"], "failed")
        retry = self._claim_first()
        self.assertNotEqual(retry["lease_token"], claim["lease_token"])
        status = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )
        self.assertNotEqual(status["status"], "completed")

    def test_request_cannot_complete_until_every_stage_has_evidence(self):
        for stage in ERASURE_STAGES[:-1]:
            claim = self.ledger.claim_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=stage, worker_id="worker-a",
            )
            self.ledger.complete_stage(
                owner_id=self.owner, request_id=self.request["request_id"],
                stage_name=stage, worker_id="worker-a",
                lease_token=claim["lease_token"], adapter_version="adapter-v1",
                evidence_ref=f"audit://erasure/{stage}/verified",
            )
        status = self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )
        self.assertEqual(status["status"], "in_progress")
        final_claim = self.ledger.claim_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[-1], worker_id="worker-a",
        )
        final = self.ledger.complete_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[-1], worker_id="worker-a",
            lease_token=final_claim["lease_token"], adapter_version="verify-v1",
            evidence_ref="audit://erasure/final/verified",
        )
        self.assertEqual(final["request_status"], "completed")
        self.assertEqual(self.ledger.get_request(
            owner_id=self.owner, request_id=self.request["request_id"],
        )["status"], "completed")


    def test_internal_dispatch_queue_returns_only_next_eligible_stage(self):
        rows = self.ledger.list_dispatchable_requests(limit=10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["owner_id"], self.owner)
        self.assertEqual(rows[0]["request_id"], self.request["request_id"])
        self.assertEqual(rows[0]["stage_name"], ERASURE_STAGES[0])
        self.assertEqual(rows[0]["stage_status"], "pending")

    def test_internal_dispatch_queue_never_skips_blocked_or_running_stages(self):
        claim = self._claim_first()
        self.ledger.fail_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a",
            lease_token=claim["lease_token"], reason_code="adapter_unavailable",
            blocked=True,
        )
        self.assertEqual(self.ledger.list_dispatchable_requests(), [])

    def test_internal_dispatch_queue_requires_opt_in_for_failed_requests(self):
        claim = self._claim_first()
        self.ledger.fail_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a",
            lease_token=claim["lease_token"], reason_code="temporary_failure",
        )
        self.assertEqual(self.ledger.list_dispatchable_requests(), [])
        retryable = self.ledger.list_dispatchable_requests(include_failed=True)
        self.assertEqual(len(retryable), 1)
        self.assertEqual(retryable[0]["stage_status"], "failed")

    def test_internal_dispatch_queue_is_bounded_and_validates_policy(self):
        with self.assertRaises(ValueError):
            self.ledger.list_dispatchable_requests(limit=0)
        with self.assertRaises(ValueError):
            self.ledger.list_dispatchable_requests(include_failed=1)


    def test_internal_dispatch_queue_advances_only_after_prior_stage_completion(self):
        claim = self._claim_first()
        self.ledger.complete_stage(
            owner_id=self.owner, request_id=self.request["request_id"],
            stage_name=ERASURE_STAGES[0], worker_id="worker-a",
            lease_token=claim["lease_token"], adapter_version="sessions-v1",
            evidence_ref="auth-session-revocation:verified",
        )
        rows = self.ledger.list_dispatchable_requests()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["stage_name"], ERASURE_STAGES[1])
        self.assertEqual(rows[0]["stage_status"], "pending")


if __name__ == "__main__":
    unittest.main()
