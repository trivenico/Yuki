"""Trusted reference composition for the tenant delegation recovery service.

This module wires already-constructed tenant-scoped primitives together. It
never resolves identity, loads providers, grants permissions, approves tasks,
or starts worker threads. The operator remains responsible for constructing
stores and callbacks from authenticated deployment configuration.
"""
from __future__ import annotations

from typing import Callable

from automation.task_ownership import TaskOwnerContext
from automation.tenant_agent_coordinator import TenantAgentCoordinator
from automation.tenant_delegation_supervisor import TenantDelegationSupervisor
from automation.tenant_recovery_journal import TenantRecoveryDecisionJournal
from automation.tenant_recovery_processor import (
    TenantRecoveryDecisionBatchProcessor,
    TenantRecoveryDecisionProcessor,
)


def build_tenant_delegation_supervisor(
    *,
    coordinator: TenantAgentCoordinator,
    owner: TaskOwnerContext,
    journal: TenantRecoveryDecisionJournal,
    authorize: Callable[[str, str, str], bool],
    retry_subtask: Callable,
    recover_lease: Callable,
    poll_interval_seconds: float = 5.0,
    max_plans_per_cycle: int = 100,
    max_recovery_decisions_per_cycle: int = 20,
    max_backoff_seconds: float = 300.0,
    observer: Callable[[str, dict], None] | None = None,
) -> TenantDelegationSupervisor:
    """Compose plan reconciliation and approved recovery decision processing.

    retry_subtask must delegate to the coordinator explicit owner-approved
    retry API. recover_lease must use exact-task tenant-store lease recovery
    with its independent task:lease:recover authorization. Both callbacks
    receive the captured trusted owner and immutable decision.
    """
    if type(coordinator) is not TenantAgentCoordinator:
        raise TypeError("a trusted TenantAgentCoordinator is required")
    if type(owner) is not TaskOwnerContext or coordinator.owner != owner:
        raise ValueError("coordinator must be bound to the exact trusted owner context")
    if type(journal) is not TenantRecoveryDecisionJournal:
        raise TypeError("a TenantRecoveryDecisionJournal is required")
    if not callable(authorize) or not callable(retry_subtask) or not callable(recover_lease):
        raise TypeError("trusted authorization and recovery callbacks are required")

    processor = TenantRecoveryDecisionProcessor(
        journal,
        service_actor_id=coordinator.service_actor_id,
        authorize=authorize,
        retry_subtask=retry_subtask,
        recover_lease=recover_lease,
    )
    batch = TenantRecoveryDecisionBatchProcessor.from_journal(
        processor, journal=journal, owner=owner,
    )
    return TenantDelegationSupervisor(
        coordinator,
        lambda: coordinator.list_plan_ids(limit=max_plans_per_cycle),
        poll_interval_seconds=poll_interval_seconds,
        max_plans_per_cycle=max_plans_per_cycle,
        max_backoff_seconds=max_backoff_seconds,
        observer=observer,
        process_recovery_decisions=batch,
        max_recovery_decisions_per_cycle=max_recovery_decisions_per_cycle,
    )
