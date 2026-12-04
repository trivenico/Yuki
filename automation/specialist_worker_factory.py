"""Build workers only from explicitly enabled, reviewed specialist registrations.

The catalog is descriptive metadata, not an executable plugin system. This
factory requires an explicit agent-to-role mapping and verifies that every
selected agent advertises at least one stable catalog capability ID.
"""
from __future__ import annotations

from typing import Callable, Mapping

from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.capability_catalog import CAPABILITIES
from automation.specialist_worker import (
    SpecialistTaskWorker,
    build_handlers_from_provider_manager,
)
from automation.task_ownership import TaskOwnerContext
from automation.task_runtime import TaskRuntime
from automation.tenant_specialist_worker import TenantSpecialistTaskWorker
from automation.tenant_workflow_store import TenantWorkflowRunStore

_SUPPORTED_CATALOG_IDS = frozenset(item.capability_id for item in CAPABILITIES)


def build_registered_specialist_worker(
    *,
    coordinator: SpecialistAgentCoordinator,
    runtime: TaskRuntime,
    actor_id: str,
    worker_id: str,
    service_actor_id: str,
    provider_manager,
    agent_roles: Mapping[str, str],
    provider_preferences: Mapping[str, tuple[str, ...]] | None = None,
    allow_cloud: bool = False,
) -> SpecialistTaskWorker:
    """Create a worker from enabled registry entries and explicit role mappings.

    This does not register agents, grant permissions, approve tasks, or start a
    worker. The caller must separately invoke run_once/run_concurrently.
    """
    if not isinstance(coordinator, SpecialistAgentCoordinator):
        raise TypeError("coordinator must be a SpecialistAgentCoordinator.")
    if not isinstance(runtime, TaskRuntime):
        raise TypeError("runtime must be a TaskRuntime.")
    if coordinator.runtime is not runtime:
        raise ValueError("coordinator and worker factory must share the same task runtime.")
    if not isinstance(agent_roles, Mapping) or not agent_roles or len(agent_roles) > 32:
        raise ValueError("agent_roles must be a non-empty bounded mapping.")

    registry = coordinator.list_agents(actor_id=actor_id)
    by_id = {item["agent_id"]: item for item in registry}
    for agent_id in agent_roles:
        registered = by_id.get(agent_id)
        if registered is None:
            raise PermissionError("worker mapping references an unregistered agent.")
        if registered["enabled"] is not True:
            raise PermissionError("disabled specialists cannot be wired to a worker.")
        if registered.get("action") != "emit":
            raise ValueError("only emit-mode specialists can use the text-only worker.")
        if not (_SUPPORTED_CATALOG_IDS & set(registered["capabilities"])):
            raise ValueError("worker agents must advertise a stable catalog capability ID.")

    handlers = build_handlers_from_provider_manager(
        provider_manager,
        agent_roles,
        provider_preferences=provider_preferences,
        allow_cloud=allow_cloud,
    )
    return SpecialistTaskWorker(
        runtime,
        worker_id=worker_id,
        service_actor_id=service_actor_id,
        handlers=handlers,
    )



def build_tenant_specialist_worker(
    *,
    store: TenantWorkflowRunStore,
    owner: TaskOwnerContext,
    worker_id: str,
    service_actor_id: str,
    authorize: Callable[[str, str, str], bool],
    provider_manager,
    agent_roles: Mapping[str, str],
    provider_preferences: Mapping[str, tuple[str, ...]] | None = None,
    allow_cloud: bool = False,
    lease_seconds: int = 300,
) -> TenantSpecialistTaskWorker:
    """Build a tenant-bound worker from trusted host-supplied owner and role config.

    The owner context must come from the trusted host resolver, never a task,
    prompt, or model-produced field. This builder does not start the worker,
    grant permissions, approve tasks, or enable cross-principal scheduling.
    """
    if not isinstance(store, TenantWorkflowRunStore):
        raise TypeError("store must be a TenantWorkflowRunStore.")
    if type(owner) is not TaskOwnerContext:
        raise TypeError("trusted TaskOwnerContext is required.")
    handlers = build_handlers_from_provider_manager(
        provider_manager,
        agent_roles,
        provider_preferences=provider_preferences,
        allow_cloud=allow_cloud,
    )
    return TenantSpecialistTaskWorker(
        store,
        owner=owner,
        worker_id=worker_id,
        service_actor_id=service_actor_id,
        authorize=authorize,
        handlers=handlers,
        lease_seconds=lease_seconds,
    )



def build_tenant_task_agent_worker(
    *,
    store: TenantWorkflowRunStore,
    owner: TaskOwnerContext,
    worker_id: str,
    service_actor_id: str,
    authorize: Callable[[str, str, str], bool],
    task_agent_handlers: Mapping[str, object],
    lease_seconds: int = 300,
) -> TenantSpecialistTaskWorker:
    """Build a tenant worker with explicitly reviewed task-aware agent handlers.

    Each handler must be a TaskAgentHandler created by trusted host composition.
    This path is opt-in; the existing text-only provider worker remains unchanged.
    """
    from automation.task_agent_handler import TaskAgentHandler

    if not isinstance(store, TenantWorkflowRunStore):
        raise TypeError("store must be a TenantWorkflowRunStore.")
    if type(owner) is not TaskOwnerContext:
        raise TypeError("trusted TaskOwnerContext is required.")
    if not isinstance(task_agent_handlers, Mapping) or not task_agent_handlers or len(task_agent_handlers) > 32:
        raise ValueError("task_agent_handlers must be a non-empty bounded mapping.")
    validated = {}
    for agent_id, handler in task_agent_handlers.items():
        if not isinstance(handler, TaskAgentHandler):
            raise TypeError("task-aware handlers must be explicit TaskAgentHandler instances.")
        validated[agent_id] = handler
    return TenantSpecialistTaskWorker(
        store,
        owner=owner,
        worker_id=worker_id,
        service_actor_id=service_actor_id,
        authorize=authorize,
        handlers=validated,
        lease_seconds=lease_seconds,
    )



def build_tenant_encrypted_memory_agent_worker(
    *,
    store: TenantWorkflowRunStore,
    owner: TaskOwnerContext,
    worker_id: str,
    service_actor_id: str,
    authorize: Callable[[str, str, str], bool],
    agent_id: str,
    provider,
    encrypted_memory_store,
    harness_factory,
    toolbox_factory,
    tool_definitions,
    system_text: str | None = None,
    lease_seconds: int = 300,
):
    """Build a tenant worker with one task agent bound to encrypted memory.

    This is the complete opt-in library composition path: task-scoped agent
    execution, encrypted retrieval, automatic durable cleanup enqueue, and
    tenant-bound worker registration. Vault/provider construction and runtime
    startup remain the responsibility of the trusted deployment host.
    """
    from automation.encrypted_memory_context import build_encrypted_memory_task_agent_handler

    if not isinstance(agent_id, str) or not agent_id.strip() or len(agent_id) > 64:
        raise ValueError("agent_id must be bounded non-empty text")
    handler = build_encrypted_memory_task_agent_handler(
        provider=provider,
        store=encrypted_memory_store,
        owner=owner,
        harness_factory=harness_factory,
        toolbox_factory=toolbox_factory,
        tool_definitions=tool_definitions,
        system_text=system_text,
    )
    return build_tenant_task_agent_worker(
        store=store,
        owner=owner,
        worker_id=worker_id,
        service_actor_id=service_actor_id,
        authorize=authorize,
        task_agent_handlers={agent_id: handler},
        lease_seconds=lease_seconds,
    )
