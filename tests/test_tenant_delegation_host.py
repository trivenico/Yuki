from __future__ import annotations

import pytest

from automation.task_ownership import TaskOwnerContext
from automation.tenant_agent_coordinator import TenantAgentCoordinator
from automation.tenant_delegation_host import build_tenant_delegation_supervisor
from automation.tenant_delegation_supervisor import TenantDelegationSupervisor
from automation.tenant_recovery_journal import TenantRecoveryDecisionJournal


def _coordinator(owner):
    coordinator = object.__new__(TenantAgentCoordinator)
    coordinator.owner = owner
    coordinator.service_actor_id = "planner-service"
    coordinator.list_plan_ids = lambda *, limit=100: ("plan-a",)
    coordinator.recover_plan = lambda *, plan_id: None
    return coordinator


def test_reference_host_composes_scoped_supervisor_and_recovery_processor():
    owner = TaskOwnerContext("tenant-a", "principal-a")
    coordinator = _coordinator(owner)
    journal = object.__new__(TenantRecoveryDecisionJournal)
    supervisor = build_tenant_delegation_supervisor(
        coordinator=coordinator,
        owner=owner,
        journal=journal,
        authorize=lambda actor, action, resource: True,
        retry_subtask=lambda context, decision: None,
        recover_lease=lambda context, decision: None,
    )

    assert type(supervisor) is TenantDelegationSupervisor
    assert supervisor.coordinator is coordinator
    assert supervisor.max_plans_per_cycle == 100
    assert supervisor.process_recovery_decisions is not None
    assert supervisor.run_cycle()["processed"] == 1


def test_reference_host_rejects_owner_mismatch():
    owner = TaskOwnerContext("tenant-a", "principal-a")
    another_owner = TaskOwnerContext("tenant-b", "principal-b")
    with pytest.raises(ValueError, match="exact trusted owner"):
        build_tenant_delegation_supervisor(
            coordinator=_coordinator(owner),
            owner=another_owner,
            journal=object.__new__(TenantRecoveryDecisionJournal),
            authorize=lambda actor, action, resource: True,
            retry_subtask=lambda context, decision: None,
            recover_lease=lambda context, decision: None,
        )


def test_reference_host_requires_explicit_recovery_callbacks():
    owner = TaskOwnerContext("tenant-a", "principal-a")
    with pytest.raises(TypeError, match="callbacks"):
        build_tenant_delegation_supervisor(
            coordinator=_coordinator(owner),
            owner=owner,
            journal=object.__new__(TenantRecoveryDecisionJournal),
            authorize=lambda actor, action, resource: True,
            retry_subtask=None,
            recover_lease=lambda context, decision: None,
        )
