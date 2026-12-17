"""Trusted composition adapters for concrete Yuki storage-owning services.

These helpers register existing services; they do not construct databases,
change ownership, or bypass the service's authorization and lifecycle APIs.
"""
from __future__ import annotations

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.storage_routing import (
    DataLocality,
    StorageDomain,
    StorageOperation,
    StorageRegistration,
    StorageRegistry,
)


def register_task_runtime_storage(
    registry: StorageRegistry,
    task_runtime: TaskRuntime,
    *,
    route_id: str = "task-runtime",
    approved: bool = False,
    healthy: bool = False,
) -> StorageRegistration:
    """Register the real task facade backed by its durable SQLite journal.

    The route returns the TaskRuntime facade, never its raw SQLite store. Every
    operation must still pass through TaskRuntime's actor authorization,
    owner-scoped lookups, lease checks and state-transition rules.

    Approval and health default to false. Trusted composition must set them
    explicitly after policy review and an actual storage health check.
    """
    if not isinstance(registry, StorageRegistry):
        raise TypeError("registry must be a StorageRegistry")
    if not isinstance(task_runtime, TaskRuntime):
        raise TypeError("task_runtime must be a TaskRuntime")
    if not isinstance(task_runtime.store, WorkflowRunStore):
        raise TypeError("task_runtime must own a WorkflowRunStore")
    if not isinstance(route_id, str) or not route_id.strip() or route_id != route_id.strip() or len(route_id) > 128:
        raise ValueError("invalid_storage_route_id")
    if type(approved) is not bool or type(healthy) is not bool:
        raise ValueError("storage_approval_and_health_must_be_boolean")

    registration = StorageRegistration(
        route_id=route_id,
        domain=StorageDomain.TASK_LIFECYCLE,
        service="task_runtime",
        backend="sqlite",
        locality=DataLocality.LOCAL,
        repository=task_runtime,
        capabilities=frozenset({StorageOperation.READ, StorageOperation.WRITE}),
        approved=approved,
        healthy=healthy,
    )
    registry.register(registration)
    return registration


from core.postgres_owner_operation_coordinator import PostgresOwnerOperationCoordinator


def register_owner_coordinator_storage(
    registry: StorageRegistry,
    coordinator: PostgresOwnerOperationCoordinator,
    *,
    route_id: str = "owner-coordinator",
    approved: bool = False,
    healthy: bool = False,
) -> StorageRegistration:
    """Register the existing PostgreSQL owner-coordinator facade, never its pool.

    Callers retain the coordinator's fenced owner-operation, context-lease,
    consent and audit APIs. Approval and health are explicit and fail closed.
    """
    if not isinstance(registry, StorageRegistry):
        raise TypeError("registry must be a StorageRegistry")
    if not isinstance(coordinator, PostgresOwnerOperationCoordinator):
        raise TypeError("coordinator must be a PostgresOwnerOperationCoordinator")
    if not isinstance(route_id, str) or not route_id.strip() or route_id != route_id.strip() or len(route_id) > 128:
        raise ValueError("invalid_storage_route_id")
    if type(approved) is not bool or type(healthy) is not bool:
        raise ValueError("storage_approval_and_health_must_be_boolean")

    registration = StorageRegistration(
        route_id=route_id,
        domain=StorageDomain.OWNER_COORDINATION,
        service="owner_coordinator",
        backend="postgres",
        locality=DataLocality.CLOUD,
        repository=coordinator,
        capabilities=frozenset({
            StorageOperation.READ, StorageOperation.WRITE, StorageOperation.COORDINATE,
        }),
        approved=approved,
        healthy=healthy,
    )
    registry.register(registration)
    return registration


from core.conversation_store import ConversationStore


def register_conversation_storage(
    registry: StorageRegistry,
    conversation_store: ConversationStore,
    *,
    route_id: str = "conversation-store",
    approved: bool = False,
    healthy: bool = False,
) -> StorageRegistration:
    """Register the concrete SQLite or PostgreSQL conversation-store facade.

    PostgreSQL is tested before its ConversationStore base class. The adapter
    exposes only READ/WRITE because the store API has no permanent-delete
    operation; deletion must continue through its dedicated owner-erasure path.
    """
    if not isinstance(registry, StorageRegistry):
        raise TypeError("registry must be a StorageRegistry")
    if not isinstance(conversation_store, ConversationStore):
        raise TypeError("conversation_store must be a ConversationStore")
    if not isinstance(route_id, str) or not route_id.strip() or route_id != route_id.strip() or len(route_id) > 128:
        raise ValueError("invalid_storage_route_id")
    if type(approved) is not bool or type(healthy) is not bool:
        raise ValueError("storage_approval_and_health_must_be_boolean")

    try:
        from core.postgres_conversation_store import PostgresConversationStore
    except ImportError:
        PostgresConversationStore = None
    if PostgresConversationStore is not None and isinstance(conversation_store, PostgresConversationStore):
        backend, locality = "postgres", DataLocality.CLOUD
    elif type(conversation_store) is ConversationStore:
        backend, locality = "sqlite", DataLocality.LOCAL
    else:
        raise TypeError("unsupported_conversation_store_backend")

    registration = StorageRegistration(
        route_id=route_id,
        domain=StorageDomain.CONVERSATION,
        service="conversation_repository",
        backend=backend,
        locality=locality,
        repository=conversation_store,
        capabilities=frozenset({StorageOperation.READ, StorageOperation.WRITE}),
        approved=approved,
        healthy=healthy,
    )
    registry.register(registration)
    return registration


from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository


def register_knowledge_storage(
    registry: StorageRegistry,
    knowledge_repository: KnowledgeGenerationRepository,
    *,
    route_id: str = "knowledge-core",
    approved: bool = False,
    healthy: bool = False,
) -> StorageRegistration:
    """Register the authorized Knowledge Core repository facade, never SQLite.

    The repository retains fresh-session authorization, workspace/source grants,
    secure-reader verification, and trusted parser verification. Registration
    does not initialize its schema or prove callback/database health.
    """
    if not isinstance(registry, StorageRegistry):
        raise TypeError("registry must be a StorageRegistry")
    if not isinstance(knowledge_repository, KnowledgeGenerationRepository):
        raise TypeError("knowledge_repository must be a KnowledgeGenerationRepository")
    if not isinstance(route_id, str) or not route_id.strip() or route_id != route_id.strip() or len(route_id) > 128:
        raise ValueError("invalid_storage_route_id")
    if type(approved) is not bool or type(healthy) is not bool:
        raise ValueError("storage_approval_and_health_must_be_boolean")

    registration = StorageRegistration(
        route_id=route_id,
        domain=StorageDomain.KNOWLEDGE,
        service="knowledge_core",
        backend="sqlite",
        locality=DataLocality.LOCAL,
        repository=knowledge_repository,
        capabilities=frozenset({
            StorageOperation.READ, StorageOperation.WRITE, StorageOperation.SEARCH,
        }),
        approved=approved,
        healthy=healthy,
    )
    registry.register(registration)
    return registration


from automation.agent_coordinator import SpecialistAgentCoordinator


def register_specialist_control_storage(
    registry: StorageRegistry,
    coordinator: SpecialistAgentCoordinator,
    *,
    route_id: str = "specialist-control",
    approved: bool = False,
    healthy: bool = False,
) -> StorageRegistration:
    """Register the trusted specialist coordinator facade, not its SQLite DB.

    The coordinator retains its own authorization gateway/callback, delegation
    checks, task-runtime boundaries and persistence lifecycle. This route does
    not start workers or grant model/tool execution permissions.
    """
    if not isinstance(registry, StorageRegistry):
        raise TypeError("registry must be a StorageRegistry")
    if not isinstance(coordinator, SpecialistAgentCoordinator):
        raise TypeError("coordinator must be a SpecialistAgentCoordinator")
    if not isinstance(route_id, str) or not route_id.strip() or route_id != route_id.strip() or len(route_id) > 128:
        raise ValueError("invalid_storage_route_id")
    if type(approved) is not bool or type(healthy) is not bool:
        raise ValueError("storage_approval_and_health_must_be_boolean")

    registration = StorageRegistration(
        route_id=route_id,
        domain=StorageDomain.SPECIALIST_CONTROL,
        service="specialist_control_plane",
        backend="sqlite",
        locality=DataLocality.LOCAL,
        repository=coordinator,
        capabilities=frozenset({
            StorageOperation.READ, StorageOperation.WRITE, StorageOperation.COORDINATE,
        }),
        approved=approved,
        healthy=healthy,
    )
    registry.register(registration)
    return registration
