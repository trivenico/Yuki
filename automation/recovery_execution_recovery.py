"""Two-stage host-only recovery coordinator for quarantined sandbox executions."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class PreparedRecovery:
    """Signed termination receipt prepared for an explicit operator decision."""
    receipt: dict
    worker_host_id: str
    run_id: str
    evidence_ref: str
    observed_at: str


class RecoveryExecutionRecoveryCoordinator:
    """Prepare evidence separately from the operator-authorized lease clearance.

    This coordinator belongs on the trusted worker host. It never exposes the
    lease token in its result and never clears quarantine during preparation.
    """

    def __init__(self, *, lease_store, supervisor, worker_host_id: str,
                 maximum_receipt_age_seconds: int = 900):
        if not callable(getattr(lease_store, "quarantined_execution_identity_for_host_supervisor", None)):
            raise TypeError("recovery_lease_store_host_supervisor_interface_required")
        if not callable(getattr(lease_store, "clear_quarantine", None)):
            raise TypeError("recovery_lease_store_clearance_interface_required")
        if getattr(supervisor, "worker_host_id", None) != worker_host_id:
            raise ValueError("recovery_supervisor_worker_host_mismatch")
        for method in ("terminate_and_attest", "verify_receipt"):
            if not callable(getattr(supervisor, method, None)):
                raise TypeError("recovery_supervisor_interface_required")
        if not isinstance(worker_host_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", worker_host_id):
            raise ValueError("recovery_coordinator_worker_host_invalid")
        if type(maximum_receipt_age_seconds) is not int or not 1 <= maximum_receipt_age_seconds <= 86400:
            raise ValueError("recovery_receipt_age_limit_invalid")
        self.lease_store = lease_store
        self.supervisor = supervisor
        self.worker_host_id = worker_host_id
        self.maximum_receipt_age_seconds = maximum_receipt_age_seconds

    def prepare(self, *, evidence_ref: str) -> PreparedRecovery:
        binding = self.lease_store.quarantined_execution_identity_for_host_supervisor()
        if binding["worker_host_id"] != self.worker_host_id:
            raise RuntimeError("recovery_quarantined_worker_host_mismatch")
        receipt = self.supervisor.terminate_and_attest(
            lease_token=binding["lease_token"], run_id=binding["run_id"],
            evidence_ref=evidence_ref,
        )
        verified = self.supervisor.verify_receipt(
            receipt, lease_token=binding["lease_token"], run_id=binding["run_id"],
        )
        self.lease_store.persist_prepared_recovery(
            termination_evidence=verified, receipt=receipt,
        )
        return PreparedRecovery(
            receipt=receipt, worker_host_id=verified.worker_host_id,
            run_id=verified.run_id, evidence_ref=verified.evidence_ref,
            observed_at=verified.observed_at,
        )

    def load_prepared(self) -> PreparedRecovery:
        """Resume a previously prepared receipt after worker/process restart."""
        stored = self.lease_store.load_prepared_recovery()
        return PreparedRecovery(
            receipt=stored["receipt"], worker_host_id=stored["worker_host_id"],
            run_id=stored["run_id"], evidence_ref=stored["evidence_ref"],
            observed_at=stored["observed_at"],
        )

    def approve_and_clear(self, *, prepared: PreparedRecovery | None = None, actor_id: str,
                          now: datetime | None = None) -> dict:
        if prepared is None:
            prepared = self.load_prepared()
        if not isinstance(prepared, PreparedRecovery):
            raise TypeError("prepared_recovery_evidence_required")
        if not isinstance(actor_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,99}", actor_id):
            raise ValueError("recovery_operator_actor_invalid")
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("recovery_operator_time_must_be_timezone_aware")
        binding = self.lease_store.quarantined_execution_identity_for_host_supervisor()
        if binding["worker_host_id"] != self.worker_host_id or binding["run_id"] != prepared.run_id:
            raise RuntimeError("prepared_recovery_no_longer_matches_quarantine")
        # Re-verify the signed receipt against the live lease token at approval
        # time; never trust a caller-constructed VerifiedSandboxTermination.
        verified = self.supervisor.verify_receipt(
            prepared.receipt, lease_token=binding["lease_token"], run_id=binding["run_id"],
        )
        if (verified.worker_host_id != prepared.worker_host_id
                or verified.run_id != prepared.run_id
                or verified.evidence_ref != prepared.evidence_ref
                or verified.observed_at != prepared.observed_at):
            raise ValueError("prepared_recovery_receipt_binding_mismatch")
        observed = datetime.fromisoformat(verified.observed_at.replace("Z", "+00:00"))
        age = (current.astimezone(timezone.utc) - observed.astimezone(timezone.utc)).total_seconds()
        if age < 0 or age > self.maximum_receipt_age_seconds:
            raise ValueError("recovery_termination_receipt_stale")
        result = self.lease_store.clear_quarantine(
            actor_id=actor_id, termination_evidence=verified, now=current,
        )
        return {
            "state": result["state"],
            "previous_worker_host_id": result["previous_worker_host_id"],
            "termination_receipt_sha256": result["termination_receipt_sha256"],
            "operator_actor_id": actor_id,
            "automatic_replay_performed": False,
        }
