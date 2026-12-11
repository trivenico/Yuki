"""Fail-closed, health-aware specialist selection.

This component returns a routing decision only. It never dispatches work,
changes permissions, probes providers, or retries an invocation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from automation.agent_coordinator import (
    AgentPlanError, SpecialistAgentCoordinator, SubtaskSpec,
)
from automation.agent_health import AgentHealthStore
from automation.provider_health import ProviderHealthStore


@dataclass(frozen=True)
class RoutingDecision:
    agent_id: str
    provider_id: str
    worker_count: int
    outcome_count: int
    success_rate: float | None
    median_latency_ms: float | None
    rationale: tuple[str, ...]


class HealthAwareAgentRouter:
    """Select an enabled, authorized-by-manifest, live and provider-healthy agent.

    The caller must still use the coordinator's normal authorization and
    approval/dispatch path. Provider association is trusted configuration,
    never model- or task-supplied input.
    """

    def __init__(
        self,
        coordinator: SpecialistAgentCoordinator,
        agent_health: AgentHealthStore,
        provider_health: ProviderHealthStore,
        *,
        provider_by_agent: Mapping[str, str],
        stale_after_seconds: int = 90,
    ) -> None:
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator_invalid")
        if not isinstance(agent_health, AgentHealthStore):
            raise TypeError("agent_health_invalid")
        if not isinstance(provider_health, ProviderHealthStore):
            raise TypeError("provider_health_invalid")
        if not isinstance(provider_by_agent, Mapping) or not provider_by_agent:
            raise ValueError("provider_mapping_required")
        if type(stale_after_seconds) is not int or not 5 <= stale_after_seconds <= 3600:
            raise ValueError("stale_after_seconds_out_of_range")
        mapping = dict(provider_by_agent)
        for agent_id, provider_id in mapping.items():
            provider_health._validate_agent(agent_id)
            provider_health._validate_provider(provider_id)
        self.coordinator = coordinator
        self.agent_health = agent_health
        self.provider_health = provider_health
        self.provider_by_agent = mapping
        self.stale_after_seconds = stale_after_seconds

    def select(
        self, subtask: SubtaskSpec, *, require_worker_health: bool = True,
    ) -> RoutingDecision:
        if type(require_worker_health) is not bool:
            raise ValueError("require_worker_health_must_be_boolean")
        items = self.coordinator._validate_subtasks((subtask,), self.coordinator.max_subtasks)
        required = set(items[0].required_capabilities)
        permissions = set(items[0].required_permissions)

        self.coordinator._refresh_agent_registry()
        with self.coordinator._agent_lock:
            agents = tuple(self.coordinator.agents.values())

        worker_rows = (
            {
                row["agent_id"]: row
                for row in self.agent_health.snapshot(
                    stale_after_seconds=self.stale_after_seconds
                )
            }
            if require_worker_health else {}
        )
        candidates = []
        for agent in agents:
            if not agent.enabled or not required <= agent.capabilities:
                continue
            if not permissions <= agent.permissions:
                continue
            provider_id = self.provider_by_agent.get(agent.agent_id)
            if provider_id is None or not self.provider_health.provider_available(provider_id):
                continue
            worker = worker_rows.get(agent.agent_id)
            if require_worker_health and (
                not worker or worker["status"] != "healthy" or worker["active_workers"] < 1
            ):
                continue
            metrics = self.provider_health.agent_metrics(agent.agent_id)
            success_rate = metrics["success_rate"]
            latency = metrics["median_latency_ms"]
            # Unknown metrics are neutral; observed reliability and latency
            # break ties only after capability fit.
            candidates.append((
                len(agent.capabilities - required),
                -(success_rate if success_rate is not None else 0.5),
                latency if latency is not None else float("inf"),
                agent.agent_id,
                provider_id,
                worker["active_workers"] if worker else 0,
                metrics,
            ))

        if not candidates:
            raise AgentPlanError(
                f"no healthy specialist supports subtask {subtask.subtask_id}."
            )
        chosen = sorted(candidates, key=lambda item: item[:4])[0]
        metrics = chosen[6]
        return RoutingDecision(
            agent_id=chosen[3],
            provider_id=chosen[4],
            worker_count=chosen[5],
            outcome_count=metrics["outcome_count"],
            success_rate=metrics["success_rate"],
            median_latency_ms=metrics["median_latency_ms"],
            rationale=(
                "capability_and_permission_match",
                "agent_enabled",
                *(("worker_heartbeat_fresh",) if require_worker_health else ("worker_liveness_not_required_for_durable_queueing",)),
                "provider_probe_fresh_and_breaker_closed",
                "deterministic_reliability_latency_tiebreak",
            ),
        )
