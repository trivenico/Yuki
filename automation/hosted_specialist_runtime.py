"""Hosted specialist control-plane composition for the authenticated API.

The hosted control plane exposes trusted specialist metadata, explicit
activation governance, and worker-health visibility. It deliberately starts
no workers and denies task execution until an owner-scoped execution service
and an isolated worker host are separately configured.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry
from automation.agent_catalog import AgentManifestStore
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.agent_health import AgentHealthStore
from automation.provider_health import ProviderHealthStore
from automation.hosted_agent_activation import build_hosted_agent_activation_registry
from automation.specialist_catalog import build_specialist_agents
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


@dataclass(frozen=True)
class HostedSpecialistRuntime:
    """Persistent hosted governance services; no worker process is running."""

    coordinator: SpecialistAgentCoordinator
    manifest_store: AgentManifestStore
    activation_registry: AgentActivationRegistry
    health_store: AgentHealthStore
    task_runtime: TaskRuntime
    provider_health_store: ProviderHealthStore


def build_hosted_specialist_runtime(
    workspace: str | Path,
    *,
    provider_manager,
) -> HostedSpecialistRuntime:
    """Compose the authenticated specialist registry with execution disabled.

    API authentication and role checks are enforced by
    AuthenticatedAgentRegistryAPI. The coordinator independently permits only
    registry read/manage operations. TaskRuntime remains deny-all, so adding
    this control plane cannot accidentally create executable hosted tasks.
    """
    root = Path(workspace).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    manifest_store = AgentManifestStore(str(root / "agent-manifests.sqlite3"))
    provider_health_store = ProviderHealthStore(str(root / "provider-health.sqlite3"))
    activation_registry = build_hosted_agent_activation_registry(
        root,
        provider_manager=provider_manager,
        manifest_store=manifest_store,
        provider_health_store=provider_health_store,
    )

    roles = ("research", "coding", "testing", "reporting")
    base_agents = tuple(
        SpecialistAgent(
            agent_id=role,
            name=f"Yuki {role.title()} Generalist",
            capabilities=frozenset({role}),
            action="emit",
        )
        for role in roles
    )
    agents = (*base_agents, *build_specialist_agents())

    task_runtime = TaskRuntime(
        WorkflowRunStore(str(root / "hosted-specialist-tasks.sqlite3")),
        authorize=lambda _actor, _action, _task: False,
    )
    coordinator = SpecialistAgentCoordinator(
        task_runtime,
        str(root / "hosted-specialist-registry.sqlite3"),
        agents,
        authorize=lambda actor_id, action, _resource: (
            isinstance(actor_id, str)
            and bool(actor_id.strip())
            and action in {"agent:read", "agent:manage"}
        ),
    )
    health_store = AgentHealthStore(
        str(root / "hosted-specialist-health.sqlite3"),
    )
    return HostedSpecialistRuntime(
        coordinator=coordinator,
        manifest_store=manifest_store,
        activation_registry=activation_registry,
        health_store=health_store,
        task_runtime=task_runtime,
        provider_health_store=provider_health_store,
    )
