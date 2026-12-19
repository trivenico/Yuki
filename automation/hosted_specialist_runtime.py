"""Hosted specialist control-plane composition for the authenticated web app.

The host composes persistent catalog, activation and audit stores plus trusted
provider-backed handler bindings. It deliberately does not start worker
processes or authorize task submission; worker deployment remains a separate
supervised lifecycle.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_health import AgentHealthStore
from automation.agent_deployment import AgentDeploymentSupervisor
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.specialist_catalog import build_specialist_agents, build_specialist_handlers
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.event_inbox import EventInboxStore
from automation.specialist_worker import build_provider_specialist_handlers
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


@dataclass(frozen=True)
class HostedSpecialistRuntime:
    """Persistent hosted specialist governance; no worker is running."""

    task_runtime: TaskRuntime
    coordinator: SpecialistAgentCoordinator
    manifest_store: AgentManifestStore
    activation_registry: AgentActivationRegistry
    health_store: AgentHealthStore
    deployment_supervisor: AgentDeploymentSupervisor
    tool_audit_store: SpecialistToolAuditStore
    event_inbox_store: EventInboxStore


def build_hosted_specialist_runtime(workspace: str | Path, provider_runtime) -> HostedSpecialistRuntime:
    """Build the web control plane with fail-closed provider and task boundaries.

    The provider health store and atomic provider-selection resolver are used by
    every provider-backed specialist handler. TaskRuntime denies all task
    operations until a separate owner-scoped worker deployment is composed.
    """
    root = Path(workspace).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    if provider_runtime is None or not callable(
        getattr(getattr(provider_runtime, "manager", None), "current_selection", None)
    ):
        raise TypeError("provider_runtime_selection_contract_invalid")
    if getattr(provider_runtime, "health_store", None) is None:
        raise ValueError("provider_health_store_required")
    adapter = getattr(provider_runtime, "adapter", None)
    if adapter is None:
        raise TypeError("provider_runtime_adapter_required")

    base_roles = ("research", "coding", "testing", "reporting")
    base_agents = tuple(
        SpecialistAgent(
            agent_id=role,
            name=f"Yuki {role.title()} Generalist",
            capabilities=frozenset({role}),
            action="emit",
        )
        for role in base_roles
    )
    specialist_agents = build_specialist_agents()
    agents = (*base_agents, *specialist_agents)

    role_handlers = build_provider_specialist_handlers(
        adapter,
        health_store=provider_runtime.health_store,
        provider_selection_resolver=provider_runtime.manager.current_selection,
    )
    handlers = {**role_handlers, **build_specialist_handlers(role_handlers)}
    if set(handlers) != {agent.agent_id for agent in agents}:
        raise RuntimeError("host_specialist_handler_catalog_mismatch")

    bindings = {
        agent.agent_id: TrustedHandlerBinding(
            handler=handlers[agent.agent_id],
            capabilities=agent.capabilities,
            permissions=agent.permissions,
        )
        for agent in agents
    }

    task_runtime = TaskRuntime(
        WorkflowRunStore(str(root / "hosted-specialist-tasks.sqlite3")),
        authorize=lambda _actor, _action, _task: False,
    )

    def authorize_registry(actor_id: str, action: str, _resource_id: str) -> bool:
        return (
            isinstance(actor_id, str) and bool(actor_id.strip())
            and action in {"agent:read", "agent:manage"}
        )

    coordinator = SpecialistAgentCoordinator(
        task_runtime,
        str(root / "hosted-specialist-registry.sqlite3"),
        agents,
        authorize=authorize_registry,
    )
    manifest_store = AgentManifestStore(
        str(root / "hosted-specialist-manifests.sqlite3"),
    )
    activation_registry = AgentActivationRegistry(
        str(root / "hosted-specialist-activations.sqlite3"),
        manifest_store,
        bindings,
    )
    health_store = AgentHealthStore(
        str(root / "hosted-specialist-health.sqlite3"),
    )
    deployment_supervisor = AgentDeploymentSupervisor(
        str(root / "hosted-specialist-deployments.sqlite3"),
        activation_registry, health_store,
    )
    tool_audit_store = SpecialistToolAuditStore(
        str(root / "hosted-specialist-tool-audit.sqlite3"),
    )
    event_inbox_store = EventInboxStore(
        str(root / "hosted-specialist-event-inbox.sqlite3"),
    )
    return HostedSpecialistRuntime(
        task_runtime=task_runtime,
        coordinator=coordinator,
        manifest_store=manifest_store,
        activation_registry=activation_registry,
        health_store=health_store,
        deployment_supervisor=deployment_supervisor,
        tool_audit_store=tool_audit_store,
        event_inbox_store=event_inbox_store,
    )
