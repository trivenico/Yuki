from __future__ import annotations

import pytest

from automation.tenant_agent_coordinator import TenantAgentCoordinator
from automation.tenant_delegation_supervisor import TenantDelegationSupervisor


def _coordinator(monkeypatch, recover):
    coordinator = object.__new__(TenantAgentCoordinator)
    monkeypatch.setattr(coordinator, "recover_plan", recover, raising=False)
    return coordinator


def test_cycle_isolates_plan_failures_and_continues(monkeypatch):
    visited = []

    def recover(*, plan_id):
        visited.append(plan_id)
        if plan_id == "bad":
            raise RuntimeError("sensitive backend detail")

    supervisor = TenantDelegationSupervisor(
        _coordinator(monkeypatch, recover),
        lambda: ["first", "bad", "last"],
        poll_interval_seconds=1,
        max_backoff_seconds=8,
    )
    result = supervisor.run_cycle()

    assert result == {"status": "degraded", "processed": 2, "failed": 1}
    assert visited == ["first", "bad", "last"]
    health = supervisor.health_snapshot()
    assert health.failed_plans == 1
    assert health.last_error_type == "PlanRecoveryError"
    assert health.next_delay_seconds == 1


def test_registry_failure_fails_cycle_closed_and_increases_backoff(monkeypatch):
    coordinator = _coordinator(monkeypatch, lambda *, plan_id: None)
    supervisor = TenantDelegationSupervisor(
        coordinator, lambda: ["x"] * 2,
        poll_interval_seconds=2, max_plans_per_cycle=1,
        max_backoff_seconds=8,
    )

    with pytest.raises(ValueError):
        supervisor.run_cycle()
    assert supervisor.health_snapshot().next_delay_seconds == 4


def test_registry_rejects_duplicate_and_malformed_ids(monkeypatch):
    coordinator = _coordinator(monkeypatch, lambda *, plan_id: None)
    for registry in (lambda: ["same", "same"], lambda: ["bad\x00id"]):
        supervisor = TenantDelegationSupervisor(coordinator, registry)
        with pytest.raises(ValueError):
            supervisor.run_cycle()


def test_shutdown_prevents_new_cycle(monkeypatch):
    calls = []
    coordinator = _coordinator(monkeypatch, lambda *, plan_id: calls.append(plan_id))
    supervisor = TenantDelegationSupervisor(coordinator, lambda: ["plan"])
    supervisor.request_shutdown()
    assert supervisor.run_cycle()["status"] == "stopped"
    assert calls == []
    assert supervisor.health_snapshot().state == "stopped"



def test_cycle_processes_bounded_recovery_decisions_and_reports_health(monkeypatch):
    coordinator = _coordinator(monkeypatch, lambda *, plan_id: None)
    limits = []
    supervisor = TenantDelegationSupervisor(
        coordinator,
        lambda: ["plan-1"],
        process_recovery_decisions=lambda limit: limits.append(limit) or limit,
        max_recovery_decisions_per_cycle=3,
    )
    result = supervisor.run_cycle()
    assert result == {"status": "completed", "processed": 1, "failed": 0}
    assert limits == [3]
    assert supervisor.health_snapshot().recovery_decisions_processed == 3


def test_invalid_recovery_processor_count_degrades_cycle(monkeypatch):
    coordinator = _coordinator(monkeypatch, lambda *, plan_id: None)
    supervisor = TenantDelegationSupervisor(
        coordinator,
        lambda: ["plan-1"],
        process_recovery_decisions=lambda limit: limit + 1,
        max_recovery_decisions_per_cycle=2,
    )
    result = supervisor.run_cycle()
    assert result == {"status": "degraded", "processed": 1, "failed": 1}
    assert supervisor.health_snapshot().recovery_decisions_processed == 0


def test_recovery_processor_must_be_trusted_callable_and_bound_is_validated(monkeypatch):
    coordinator = _coordinator(monkeypatch, lambda *, plan_id: None)
    with pytest.raises(TypeError):
        TenantDelegationSupervisor(coordinator, lambda: [], process_recovery_decisions=object())
    with pytest.raises(ValueError):
        TenantDelegationSupervisor(coordinator, lambda: [], max_recovery_decisions_per_cycle=0)
