import hashlib
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from core.account_erasure_coordinator import (
    AccountErasureCoordinator,
    SESSION_REVOCATION_ADAPTER_VERSION,
)
from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES, ErasureConflict
from core.auth import BuiltInAuthService


class AccountErasureCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        root = Path(self.tempdir.name)
        self.auth = BuiltInAuthService(
            str(root / "auth.sqlite3"), password_iterations=100_000,
            session_ttl_seconds=3600, max_failed_logins=3, lockout_seconds=30,
        )
        self.ledger = AccountErasureLedger(root / "erasure.sqlite3")
        self.owner = self.auth.create_account(
            "erasure.owner", "A sufficiently long password 8!",
        )
        self.auth.authenticate("erasure.owner", "A sufficiently long password 8!")
        self.request = self.ledger.create_request(
            owner_id=self.owner.user_id, idempotency_key="account-delete-once",
            actor_id=self.owner.user_id, policy_version="privacy-v1",
        )
        self.coordinator = AccountErasureCoordinator(
            self.ledger, self.auth, worker_id="trusted-erasure-worker",
        )

    def test_first_stage_disables_account_revokes_sessions_and_records_evidence(self):
        result = self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["evidence_ref"].startswith("auth-session-revocation:"))
        state = self.ledger.get_request(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        stage = state["stages"][0]
        self.assertEqual(stage["status"], "completed")
        self.assertEqual(stage["adapter_version"], SESSION_REVOCATION_ADAPTER_VERSION)
        self.assertEqual(stage["evidence_ref"], result["evidence_ref"])
        self.assertEqual(state["stages"][1]["status"], "pending")
        self.assertEqual(state["status"], "in_progress")

    def test_completed_stage_replay_is_idempotent_and_does_not_reclaim(self):
        first = self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        replay = self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(replay["status"], "completed")
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["evidence_ref"], first["evidence_ref"])

    def test_unknown_owner_is_blocked_without_claiming_success(self):
        request = self.ledger.create_request(
            owner_id="missing-owner", idempotency_key="missing-owner-delete",
            actor_id="operator", policy_version="privacy-v1",
        )
        result = self.coordinator.run_session_revocation_stage(
            owner_id="missing-owner", request_id=request["request_id"],
        )
        self.assertEqual(result["status"], "blocked")
        state = self.ledger.get_request(
            owner_id="missing-owner", request_id=request["request_id"],
        )
        self.assertEqual(state["stages"][0]["status"], "blocked")
        self.assertEqual(state["stages"][0]["reason_code"], "owner_not_found")
        self.assertNotEqual(state["status"], "completed")

    def test_foreign_owner_data_is_not_touched(self):
        other = self.auth.create_account(
            "other.owner", "A sufficiently long password 9!",
        )
        session = self.auth.authenticate(
            "other.owner", "A sufficiently long password 9!",
        )
        self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertIsNotNone(self.auth.resolve_session(session.token))
        digest = hashlib.sha256(session.token.encode("utf-8")).hexdigest()
        self.assertTrue(self.auth.resolve_session_hash(
            digest, expected_user_id=other.user_id,
        ))

    def test_auth_adapter_failure_is_recorded_without_persisting_exception_text(self):
        with patch.object(
            self.auth, "disable_and_revoke_sessions_for_erasure",
            side_effect=RuntimeError("sensitive-provider-detail"),
        ):
            with self.assertRaisesRegex(RuntimeError, "sensitive-provider-detail"):
                self.coordinator.run_session_revocation_stage(
                    owner_id=self.owner.user_id,
                    request_id=self.request["request_id"],
                )
        stage = self.ledger.get_request(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )["stages"][0]
        self.assertEqual(stage["status"], "failed")
        self.assertEqual(stage["reason_code"], "auth_adapter_error")
        self.assertNotIn("sensitive-provider-detail", str(stage))

    def test_only_session_revocation_is_executable(self):
        with self.assertRaises(ErasureConflict):
            self.ledger.claim_stage(
                owner_id=self.owner.user_id, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[1], worker_id="trusted-erasure-worker",
            )


if __name__ == "__main__":
    unittest.main()
