"""Trusted composition for gate-first execution evidence recovery.

This factory wires the existing workflow journal, owner-scoped staging and
review evidence vault to the authenticated recovery scheduler. It deliberately
does not create a scheduler thread, HTTP endpoint, or identity resolver.
"""
from __future__ import annotations

from pathlib import Path

from automation.execution_evidence_stager import ExecutionEvidenceStager
from automation.gate_first_coding_worker import (
    ExecutionEvidenceRecovery,
    ReviewEvidencePersister,
)
from automation.gate_first_recovery_scheduler import (
    GateFirstAuthenticatedRecoveryScheduler,
)
from automation.gate_first_recovery_supervisor import (
    GateFirstCodingRecoverySupervisor,
)
from automation.review_evidence_store import ReviewEvidenceStore
from automation.recovery_cycle_ledger import RecoveryCycleLedger
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


def build_gate_first_recovery_scheduler(
    *,
    workflow_store: WorkflowRunStore,
    runtime: TaskRuntime,
    service_actor_id: str,
    evidence_database_path: str,
    resolve_owner,
    staging_authorize,
    staging_task_state,
    evidence_authorize,
    evidence_task_state,
    review_allows_evidence,
    evidence_audit,
    recovery_observe_authorize,
    recovery_cycle_interrupt_authorize,
    recovery_cycle_resolve_authorize,
) -> GateFirstAuthenticatedRecoveryScheduler:
    """Compose recovery using explicit, trusted application-owned adapters.

    The runtime must already enforce service_actor_id authorization for task
    reads and completed-evidence attachment. Staging and vault callbacks must
    enforce tenant ownership and approved-review membership respectively.
    The workflow journal and staging table intentionally share one database;
    the immutable review evidence vault uses its own configured database.
    """
    if not isinstance(workflow_store, WorkflowRunStore):
        raise TypeError("workflow_store must be a WorkflowRunStore")
    if not isinstance(runtime, TaskRuntime):
        raise TypeError("runtime must be a TaskRuntime")
    if runtime.store is not workflow_store:
        raise ValueError("runtime and recovery composition must share one workflow store")
    if not callable(runtime.authorize):
        raise ValueError("runtime must have an explicit task authorization adapter")
    if (not isinstance(service_actor_id, str) or not service_actor_id
            or service_actor_id != service_actor_id.strip()
            or len(service_actor_id) > 200
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in service_actor_id)):
        raise ValueError("service_actor_id must be canonical bounded text")
    if not isinstance(evidence_database_path, str) or not evidence_database_path.strip():
        raise ValueError("evidence_database_path must be non-empty text")
    workflow_path = str(Path(workflow_store.database_path).expanduser().resolve(strict=False))
    evidence_path = str(Path(evidence_database_path).expanduser().resolve(strict=False))
    if workflow_path == evidence_path:
        raise ValueError("workflow staging and review evidence vault require distinct database paths")

    callbacks = {
        "resolve_owner": resolve_owner,
        "staging_authorize": staging_authorize,
        "staging_task_state": staging_task_state,
        "evidence_authorize": evidence_authorize,
        "evidence_task_state": evidence_task_state,
        "review_allows_evidence": review_allows_evidence,
        "evidence_audit": evidence_audit,
        "recovery_observe_authorize": recovery_observe_authorize,
        "recovery_cycle_interrupt_authorize": recovery_cycle_interrupt_authorize,
        "recovery_cycle_resolve_authorize": recovery_cycle_resolve_authorize,
    }
    for name, callback in callbacks.items():
        if not callable(callback):
            raise TypeError(f"{name} trusted callback is required")

    stager = ExecutionEvidenceStager(
        workflow_store,
        authorize=staging_authorize,
        task_state=staging_task_state,
    )
    evidence_store = ReviewEvidenceStore(
        evidence_database_path,
        authorize=evidence_authorize,
        task_state=evidence_task_state,
        review_allows_evidence=review_allows_evidence,
        audit=evidence_audit,
    )
    persister = ReviewEvidencePersister(evidence_store)
    recovery = ExecutionEvidenceRecovery(
        runtime=runtime,
        actor_id=service_actor_id,
        evidence_stager=stager,
        evidence_persister=persister,
    )
    cycle_ledger = RecoveryCycleLedger(
        workflow_store.database_path,
        authorize=recovery_observe_authorize,
        interrupt_authorize=recovery_cycle_interrupt_authorize,
        resolve_authorize=recovery_cycle_resolve_authorize,
    )
    supervisor = GateFirstCodingRecoverySupervisor(
        evidence_stager=stager,
        recovery=recovery,
        cycle_ledger=cycle_ledger,
    )
    return GateFirstAuthenticatedRecoveryScheduler(
        supervisor=supervisor,
        resolve_owner=resolve_owner,
    )
