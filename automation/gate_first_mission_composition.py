"""Trusted host composition for executable mission supervision.

This factory binds each specialist assignment to one operator-configured worker,
its evidence recovery adapter, and the shared durable mission/task stores.
It does not start a scheduler or expose an API route.
"""
from __future__ import annotations

from typing import Callable, Mapping

from automation.gate_first_coding_worker import (
    ExecutionEvidenceRecovery,
    GateFirstCodingWorker,
)
from automation.mission_execution_reconciler import MissionExecutionReconciler
from automation.mission_gate_first_worker_supervisor import (
    MissionGateFirstWorkerSupervisor,
)
from automation.mission_store import MissionStore


def build_gate_first_mission_supervisor(
    *,
    missions: MissionStore,
    workers: Mapping[str, GateFirstCodingWorker],
    evidence_stager,
    authorize_supervision: Callable[[str, str], bool],
    authorize_reconciliation: Callable[[str, str], bool],
) -> MissionGateFirstWorkerSupervisor:
    """Build one fail-closed supervisor from trusted host-owned adapters."""
    if not isinstance(missions, MissionStore):
        raise TypeError("missions must be a concrete MissionStore")
    if not callable(getattr(evidence_stager, "get_for_succeeded_task", None)):
        raise TypeError("evidence_stager must provide succeeded-task recovery reads")
    if not isinstance(workers, Mapping) or not 1 <= len(workers) <= 32:
        raise ValueError("a bounded specialist-to-worker mapping is required")
    if not callable(authorize_supervision) or not callable(authorize_reconciliation):
        raise TypeError("trusted supervision and reconciliation authorizers are required")

    validated: dict[str, GateFirstCodingWorker] = {}
    recovery_by_specialist: dict[str, ExecutionEvidenceRecovery] = {}
    actor_to_specialist: dict[str, str] = {}
    shared_runtime = None
    for specialist_id, worker in workers.items():
        if (
            not isinstance(specialist_id, str) or not specialist_id.strip()
            or len(specialist_id) > 100
            or not isinstance(worker, GateFirstCodingWorker)
        ):
            raise ValueError("worker mapping contains an invalid specialist assignment")
        if shared_runtime is None:
            shared_runtime = worker.runtime
        elif worker.runtime is not shared_runtime:
            raise ValueError("all gate-first workers must share one exact TaskRuntime")
        if worker.runtime.store.database_path != missions.database_path:
            raise ValueError("mission and worker stores must share the exact database path")
        if worker.evidence_stager is not evidence_stager:
            raise ValueError("all workers must share the configured evidence stager")
        if worker.actor_id in actor_to_specialist:
            raise ValueError("worker actor identities must be unique across specialists")
        persist_content = getattr(worker.evidence_persister, "persist_content", None)
        if not callable(persist_content):
            raise TypeError(
                "mission evidence recovery requires a trusted persister with persist_content()"
            )
        recovery = ExecutionEvidenceRecovery(
            runtime=worker.runtime, actor_id=worker.actor_id,
            evidence_stager=evidence_stager,
            evidence_persister=worker.evidence_persister,
        )
        validated[specialist_id] = worker
        recovery_by_specialist[specialist_id] = recovery
        actor_to_specialist[worker.actor_id] = specialist_id

    def resolve_actor(
        owner_id: str, mission_id: str, subtask_id: str,
        task_id: str, specialist_id: str,
    ) -> str:
        worker = validated.get(specialist_id)
        if worker is None:
            raise PermissionError("mission specialist has no configured gate-first worker")
        return worker.actor_id

    def recover_evidence(owner_id: str, actor_id: str, task_id: str) -> None:
        specialist_id = actor_to_specialist.get(actor_id)
        if specialist_id is None:
            raise PermissionError("evidence recovery actor is not configured")
        recovery_by_specialist[specialist_id].recover(
            owner_id=owner_id, task_id=task_id,
        )

    reconciler = MissionExecutionReconciler(
        missions, shared_runtime,
        authorize_reconciliation=authorize_reconciliation,
        resolve_task_actor=resolve_actor,
        recover_evidence=recover_evidence,
    )
    return MissionGateFirstWorkerSupervisor(
        missions, validated, reconciler,
        authorize_supervision=authorize_supervision,
    )
