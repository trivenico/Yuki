"""Trusted health composition for required strict-API repositories."""
from __future__ import annotations

from typing import Any

from core.storage_health import (
    StorageHealthController,
    postgres_conversation_store_probe,
    sqlite_conversation_store_probe,
    sqlite_auth_service_probe,
    sqlite_workflow_store_probe,
    sqlite_specialist_coordinator_probe,
    postgres_owner_coordinator_probe,
)
from core.storage_health_supervisor import StorageHealthSupervisor
from core.storage_routing import (
    DataLocality,
    StorageDomain,
    StorageOperation,
    StorageRegistration,
    StorageRegistry,
)


def build_conversation_storage_health_supervisor(
    store: Any, auth_service: Any, *, task_runtime: Any = None,
    specialist_coordinator: Any = None, owner_coordinator: Any = None,
    interval_seconds: float = 30.0,
) -> StorageHealthSupervisor:
    """Compose a read-only health monitor around the application's real store.

    The registration is deliberately not approved for storage-router traffic.
    This monitor observes the repository already owned by ConversationApplicationRuntime;
    it does not redirect requests or grant a new data-access capability.
    """
    from core.conversation_store import ConversationStore
    from core.auth import BuiltInAuthService

    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("unsupported_auth_service_for_health_monitor")

    if type(store) is ConversationStore:
        backend = "sqlite"
        locality = DataLocality.LOCAL
        probe = sqlite_conversation_store_probe(store)
    elif (
        type(store).__module__ == "core.postgres_conversation_store"
        and type(store).__name__ == "PostgresConversationStore"
    ):
        # Import only when the configured concrete backend is PostgreSQL.
        from core.postgres_conversation_store import PostgresConversationStore
        if type(store) is not PostgresConversationStore:
            raise TypeError("unsupported_conversation_store_for_health_monitor")
        backend = "postgres"
        locality = DataLocality.CLOUD
        probe = postgres_conversation_store_probe(store)
    else:
        raise TypeError("unsupported_conversation_store_for_health_monitor")

    registry = StorageRegistry()
    auth_probe = sqlite_auth_service_probe(auth_service)
    probes = {
        "conversation-primary-health": probe,
        "authentication-primary-health": auth_probe,
    }
    registry.register(StorageRegistration(
        route_id="conversation-primary-health",
        domain=StorageDomain.CONVERSATION,
        service="conversation_repository",
        backend=backend,
        locality=locality,
        repository=store,
        capabilities=frozenset({StorageOperation.READ}),
        approved=False,
        healthy=False,
    ))
    registry.register(StorageRegistration(
        route_id="authentication-primary-health",
        domain=StorageDomain.AUTHENTICATION,
        service="authentication_service",
        backend="sqlite",
        locality=DataLocality.LOCAL,
        repository=auth_service,
        capabilities=frozenset({StorageOperation.READ}),
        approved=False,
        healthy=False,
    ))
    if task_runtime is not None:
        from automation.task_runtime import TaskRuntime
        if not isinstance(task_runtime, TaskRuntime):
            raise TypeError("unsupported_task_runtime_for_health_monitor")
        workflow_store = task_runtime.store
        task_probe = sqlite_workflow_store_probe(workflow_store)
        registry.register(StorageRegistration(
            route_id="task-lifecycle-primary-health",
            domain=StorageDomain.TASK_LIFECYCLE,
            service="task_runtime", backend="sqlite", locality=DataLocality.LOCAL,
            repository=workflow_store, capabilities=frozenset({StorageOperation.READ}),
            approved=False, healthy=False,
        ))
        probes["task-lifecycle-primary-health"] = task_probe

    if specialist_coordinator is not None:
        from automation.agent_coordinator import SpecialistAgentCoordinator
        if not isinstance(specialist_coordinator, SpecialistAgentCoordinator):
            raise TypeError("unsupported_specialist_coordinator_for_health_monitor")
        specialist_probe = sqlite_specialist_coordinator_probe(specialist_coordinator)
        registry.register(StorageRegistration(
            route_id="specialist-control-primary-health",
            domain=StorageDomain.SPECIALIST_CONTROL,
            service="specialist_control_plane", backend="sqlite", locality=DataLocality.LOCAL,
            repository=specialist_coordinator, capabilities=frozenset({StorageOperation.READ}),
            approved=False, healthy=False,
        ))
        probes["specialist-control-primary-health"] = specialist_probe

    if owner_coordinator is not None:
        from core.postgres_owner_operation_coordinator import PostgresOwnerOperationCoordinator
        # Only the concrete PostgreSQL adapter has a trusted read-only probe.
        # Lightweight test doubles and alternate adapters must not be reported
        # healthy based on object presence or a synthetic no-op check.
        if isinstance(owner_coordinator, PostgresOwnerOperationCoordinator):
            owner_probe = postgres_owner_coordinator_probe(owner_coordinator)
            registry.register(StorageRegistration(
                route_id="owner-coordination-primary-health",
                domain=StorageDomain.OWNER_COORDINATION,
                service="owner_coordinator", backend="postgres", locality=DataLocality.CLOUD,
                repository=owner_coordinator, capabilities=frozenset({StorageOperation.READ}),
                approved=False, healthy=False,
            ))
            probes["owner-coordination-primary-health"] = owner_probe

    controller = StorageHealthController(registry)
    return StorageHealthSupervisor(controller, probes, interval_seconds=interval_seconds)
