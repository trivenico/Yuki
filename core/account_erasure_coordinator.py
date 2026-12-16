"""Narrow, fail-closed coordinator for the first account-erasure stage.

Only local sign-in disablement and local session revocation are registered here.
No user-facing API or automatic multi-stage runner is provided.
"""
from __future__ import annotations

from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES
from core.auth import BuiltInAuthService


SESSION_REVOCATION_ADAPTER_VERSION = "builtin-auth-session-revocation-v1"
_SESSION_EVIDENCE_PREFIX = "auth-session-revocation:"


class AccountErasureCoordinator:
    """Execute exactly one explicitly requested, locally supported stage.

    worker_id must be injected by trusted application/supervisor composition,
    never accepted from an HTTP request body or an end-user supplied payload.
    """

    def __init__(self, ledger: AccountErasureLedger,
                 auth_service: BuiltInAuthService, *, worker_id: str) -> None:
        if not isinstance(ledger, AccountErasureLedger):
            raise TypeError("ledger_must_be_account_erasure_ledger")
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service_must_be_builtin_auth_service")
        if (not isinstance(worker_id, str) or not worker_id.strip()
                or len(worker_id.strip()) > 200):
            raise ValueError("trusted_worker_id_required")
        self.ledger = ledger
        self.auth_service = auth_service
        self.worker_id = worker_id.strip()

    def run_session_revocation_stage(self, *, owner_id: str,
                                     request_id: str) -> dict:
        """Run only session_revocation; all other stages remain unregistered."""
        request = self.ledger.get_request(owner_id=owner_id, request_id=request_id)
        stage = next(item for item in request["stages"]
                     if item["stage_name"] == ERASURE_STAGES[0])
        if stage["status"] == "completed":
            return {
                "request_id": request_id, "stage_name": ERASURE_STAGES[0],
                "status": "completed", "evidence_ref": stage["evidence_ref"],
                "idempotent_replay": True,
            }
        if stage["status"] == "blocked":
            return {
                "request_id": request_id, "stage_name": ERASURE_STAGES[0],
                "status": "blocked", "reason_code": stage["reason_code"],
            }

        claim = self.ledger.claim_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
        )
        try:
            outcome = self.auth_service.disable_and_revoke_sessions_for_erasure(
                owner_id, request_id,
            )
        except Exception:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id,
                stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
                lease_token=claim["lease_token"], reason_code="auth_adapter_error",
            )
            raise

        if not outcome.get("owner_found"):
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id,
                stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
                lease_token=claim["lease_token"], reason_code="owner_not_found",
                blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": ERASURE_STAGES[0],
                "status": "blocked", "reason_code": "owner_not_found",
            }

        evidence_ref = outcome.get("evidence_ref")
        verified = (
            outcome.get("disabled") is True
            and outcome.get("verified") is True
            and outcome.get("remaining_unrevoked_sessions") == 0
            and isinstance(evidence_ref, str)
            and evidence_ref.startswith(_SESSION_EVIDENCE_PREFIX)
            and len(evidence_ref) <= 500
        )
        if not verified:
            self.ledger.fail_stage(
                owner_id=owner_id, request_id=request_id,
                stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
                lease_token=claim["lease_token"],
                reason_code="auth_revocation_unverified", blocked=True,
            )
            return {
                "request_id": request_id, "stage_name": ERASURE_STAGES[0],
                "status": "blocked", "reason_code": "auth_revocation_unverified",
            }

        completed = self.ledger.complete_stage(
            owner_id=owner_id, request_id=request_id,
            stage_name=ERASURE_STAGES[0], worker_id=self.worker_id,
            lease_token=claim["lease_token"],
            adapter_version=SESSION_REVOCATION_ADAPTER_VERSION,
            evidence_ref=evidence_ref,
        )
        return {
            "request_id": request_id, "stage_name": ERASURE_STAGES[0],
            "status": "completed", "request_status": completed["request_status"],
            "evidence_ref": evidence_ref, "idempotent_replay": False,
        }
