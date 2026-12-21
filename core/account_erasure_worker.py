"""One-stage-at-a-time dispatcher for a trusted account-erasure supervisor.

This is deliberately not a daemon, scheduler, or automatic multi-stage loop.
A host supervisor must authenticate the owner, inject a trusted coordinator,
invoke one step, persist/monitor the result, and explicitly schedule retries.
"""
from __future__ import annotations

from core.account_erasure_coordinator import AccountErasureCoordinator
from core.account_erasure_ledger import ERASURE_STAGES


MAX_STAGE_ATTEMPTS = 3


_STAGE_METHODS = {
    "session_revocation": "run_session_revocation_stage",
    "active_work_fence": "run_active_work_fence_stage",
    "conversations": "run_conversations_stage",
    "memory": "run_memory_stage",
    "learning": "run_learning_stage",
    "knowledge": "run_knowledge_stage",
    "credentials": "run_credentials_stage",
    "device_credentials": "run_device_credentials_stage",
    "encryption_keys": "run_encryption_keys_stage",
    "exports": "run_exports_stage",
    "logs_and_audit": "run_logs_and_audit_stage",
    "backups_and_replicas": "run_backups_and_replicas_stage",
    "final_verification": "run_final_verification_stage",
}


class AccountErasureWorker:
    """Dispatch at most one currently eligible stage per explicit invocation."""

    def __init__(self, coordinator: AccountErasureCoordinator) -> None:
        if not isinstance(coordinator, AccountErasureCoordinator):
            raise TypeError("trusted_account_erasure_coordinator_required")
        self.coordinator = coordinator

    def run_once(self, *, owner_id: str, request_id: str) -> dict:
        """Run one next stage; never skip, steal, or loop over later stages."""
        request = self.coordinator.ledger.get_request(
            owner_id=owner_id, request_id=request_id,
        )
        if not isinstance(request, dict):
            raise RuntimeError("erasure_request_invalid")
        stages = request.get("stages")
        if not isinstance(stages, list) or len(stages) != len(ERASURE_STAGES):
            raise RuntimeError("erasure_stage_inventory_invalid")

        by_name = {
            stage.get("stage_name"): stage
            for stage in stages if isinstance(stage, dict)
        }
        if len(by_name) != len(stages) or set(by_name) != set(ERASURE_STAGES):
            raise RuntimeError("erasure_stage_inventory_invalid")

        for stage_name in ERASURE_STAGES:
            stage = by_name[stage_name]
            status = stage.get("status")
            if status == "completed":
                continue
            if status == "blocked":
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": "blocked", "reason_code": stage.get("reason_code"),
                    "dispatched": False,
                }
            if status == "running":
                # A reclaim has already fenced the original worker and assigned
                # a replacement lease. That replacement must itself be fenced
                # before the ledger can release the stage for retry.
                reclaimed = stage.get("lease_fence_evidence_ref")
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": (
                        "awaiting_reclaimed_worker_fence"
                        if isinstance(reclaimed, str) and reclaimed
                        else "awaiting_worker_recovery"
                    ),
                    "original_worker_fenced": isinstance(reclaimed, str) and bool(reclaimed),
                    "dispatched": False,
                }
            if status not in {"pending", "failed"}:
                raise RuntimeError("erasure_stage_status_invalid")

            attempts = stage.get("attempts", 0)
            if type(attempts) is not int or attempts < 0:
                raise RuntimeError("erasure_stage_attempt_count_invalid")
            if status == "failed" and attempts >= MAX_STAGE_ATTEMPTS:
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "status": "failed", "reason_code": "retry_budget_exhausted",
                    "attempts": attempts, "dispatched": False,
                }

            method_name = _STAGE_METHODS.get(stage_name)
            if method_name is None:
                raise RuntimeError("erasure_stage_adapter_unavailable")
            method = getattr(self.coordinator, method_name, None)
            if not callable(method):
                raise RuntimeError("erasure_stage_adapter_unavailable")
            # Exactly one dispatch. claim_stage inside the coordinator remains
            # the authoritative ordering and lease check.
            result = method(owner_id=owner_id, request_id=request_id)
            if not isinstance(result, dict) or result.get("stage_name") != stage_name:
                raise RuntimeError("erasure_stage_result_invalid")
            return {**result, "dispatched": True}

        return {"request_id": request_id, "status": "completed", "dispatched": False}
