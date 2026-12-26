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
from automation.learning_reconciliation import LearningReconciliationWorker
from automation.learning_reconciliation_supervisor import LearningReconciliationSupervisor
from automation.maintenance_lease import SQLiteMaintenanceLeaseStore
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


def build_learning_reconciliation_supervisor(
    task_store,
    *,
    auth_service,
    learning_service,
    lease_database_path: str,
    interval_seconds: float = 300.0,
    batch_size: int = 100,
    lease_ttl_seconds: float = 900.0,
) -> LearningReconciliationSupervisor:
    """Compose owner-authorized, consent-gated learning maintenance.

    The task store is shared with the hosted control plane, but this runtime
    receives a narrow service authorization that permits only reconciliation
    for the authenticated owner currently being processed. Disabled accounts
    are excluded at enumeration and rechecked immediately before each owner.
    """
    if not callable(getattr(auth_service, "list_active_users", None)):
        raise TypeError("auth_service_must_list_active_users")
    if not callable(getattr(auth_service, "is_active_user", None)):
        raise TypeError("auth_service_must_check_active_users")
    if not callable(getattr(learning_service, "consent_state_for_owner", None)):
        raise TypeError("learning_service_must_expose_consent_state")
    if not callable(getattr(learning_service, "record_task_outcome", None)):
        raise TypeError("learning_service_must_record_task_outcomes")
    if not isinstance(lease_database_path, str) or not lease_database_path.strip():
        raise ValueError("learning_reconciliation_lease_path_required")

    def authorize(actor_id: str, action: str, task_id: str) -> bool:
        return (
            action == "task:learning:reconcile"
            and task_id == ""
            and auth_service.is_active_user(actor_id) is True
        )

    def resolve_owner(run) -> str:
        owner_id = getattr(run, "owner_id", None)
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("learning_task_owner_missing")
        return owner_id

    task_runtime = TaskRuntime(
        task_store,
        authorize=authorize,
        learning_service=learning_service,
        learning_owner_resolver=resolve_owner,
    )
    worker = LearningReconciliationWorker(
        task_runtime,
        owner_authorizer=auth_service.is_active_user,
    )

    def active_owner_ids():
        users = auth_service.list_active_users()
        return tuple(user.user_id for user in users)

    return LearningReconciliationSupervisor(
        worker,
        owner_source=active_owner_ids,
        interval_seconds=interval_seconds,
        batch_size=batch_size,
        lease_store=SQLiteMaintenanceLeaseStore(lease_database_path),
        lease_ttl_seconds=lease_ttl_seconds,
    )
