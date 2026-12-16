"""Hosted specialist control-plane composition for the authenticated web app.

This composes metadata, governance and health services only. It deliberately
does not start workers or grant task execution: a real host process adapter,
approved activation and an explicit deployment lifecycle are still required.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.agent_deployment import AgentDeploymentSupervisor
from automation.agent_health import AgentHealthStore
from automation.specialist_catalog import build_specialist_agents, build_specialist_handlers
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.event_inbox import EventInboxStore
from automation.specialist_worker import (
    build_handlers_from_provider_manager,
    build_provider_specialist_handlers,
)
from automation.provider_health import ProviderHealthStore
from automation.task_runtime import TaskRuntime
from core.delegation_authority import DelegationAuthority
from automation.workflow_store import WorkflowRunStore
from core.portable_paths import ensure_private_directory
from core.authorization_gateway import AuthorizationGateway


class _SelectedProviderProxy:
    """Resolve the provider adapter's current selection for every handler call."""

    def __init__(self, adapter) -> None:
        if adapter is None or not hasattr(adapter, "provider"):
            raise TypeError("provider_adapter must expose a provider attribute")
        self._adapter = adapter

    def _current(self):
        provider = self._adapter.provider
        if not callable(getattr(provider, "generate", None)) or not callable(
            getattr(provider, "is_available", None)
        ):
            raise RuntimeError("selected_provider_contract_invalid")
        return provider

    def is_available(self) -> bool:
        return self._current().is_available()

    def generate(self, prompt: str) -> str:
        # Capture one provider object for the full request. ProviderRuntimeManager
        # retains retired clients until shutdown, so a concurrent selection swap
        # cannot close the client while this call is in flight.
        provider = self._current()
        return provider.generate(prompt)


@dataclass(frozen=True)
class HostedSpecialistRuntime:
    """Shared hosted specialist stores and registries; no worker is running."""

    task_runtime: TaskRuntime
    coordinator: SpecialistAgentCoordinator
    manifest_store: AgentManifestStore
    activation_registry: AgentActivationRegistry
    health_store: AgentHealthStore
    deployment_supervisor: AgentDeploymentSupervisor
    tool_audit_store: SpecialistToolAuditStore
    event_inbox_store: EventInboxStore
    provider_health_store: ProviderHealthStore | None = None


def build_hosted_specialist_runtime(
    workspace: str | Path,
    provider_adapter,
    *,
    provider_manager=None,
    provider_health_store: ProviderHealthStore | None = None,
    learning_service=None,
    authorization_gateway: AuthorizationGateway | None = None,
    principal_for_actor=None,
    workload_principal_for_agent=None,
    policy_revision: str | None = None,
    learning_reconciliation_authorize=None,
) -> HostedSpecialistRuntime:
    """Build a fail-closed hosted specialist control plane for API composition.

    The authenticated API performs user/role authorization before calling the
    coordinator. The coordinator callback independently restricts its own
    surface to registry read/manage operations. TaskRuntime intentionally
    denies every task operation until a separate owner-scoped execution service
    and an isolated host worker deployment are configured.
    """
    provider = _SelectedProviderProxy(provider_adapter)
    provider._current()
    # Enforce workspace privacy at this composition boundary too; callers may
    # construct the specialist runtime without going through api.launcher.
    root = ensure_private_directory(Path(workspace).expanduser())
    if provider_health_store is not None and not isinstance(provider_health_store, ProviderHealthStore):
        raise TypeError("provider_health_store must be a ProviderHealthStore")
    if provider_health_store is not None and provider_manager is None:
        raise ValueError("provider_health_store requires provider_manager")
    if provider_manager is not None and provider_health_store is None:
        provider_health_store = ProviderHealthStore(str(root / "provider-health.sqlite3"))

    role_names = ("research", "coding", "testing", "reporting")
    base_agents = tuple(
        SpecialistAgent(
            agent_id=role,
            name=f"Yuki {role.title()} Generalist",
            capabilities=frozenset({role}),
            action="emit",
        )
        for role in role_names
    )
    specialist_agents = build_specialist_agents()
    agents = (*base_agents, *specialist_agents)

    if provider_manager is not None:
        role_handlers = build_handlers_from_provider_manager(
            provider_manager,
            {role: role for role in role_names},
            provider_health_store=provider_health_store,
            provider_ids={role: "selected-provider" for role in role_names},
        )
    else:
        role_handlers = build_provider_specialist_handlers(provider)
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

    task_database = str(root / "hosted-specialist-tasks.sqlite3")
    workflow_store = WorkflowRunStore(task_database)
    delegation_authority = DelegationAuthority(task_database)
    task_runtime = TaskRuntime(
        workflow_store,
        authorize=lambda _actor, _action, _task: False,
        learning_service=learning_service,
        delegation_authority=delegation_authority,
        learning_reconciliation_authorize=learning_reconciliation_authorize,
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
        authorize=(None if authorization_gateway is not None else authorize_registry),
        authorization_gateway=authorization_gateway,
        principal_for_actor=principal_for_actor,
        workload_principal_for_agent=workload_principal_for_agent,
        policy_revision=policy_revision,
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
        activation_registry,
        health_store,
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
        provider_health_store=provider_health_store,
    )
