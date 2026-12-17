import pytest

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.storage_composition import register_task_runtime_storage
from core.storage_routing import (
    DataClassification,
    DataLocality,
    StorageDomain,
    StorageOperation,
    StorageRegistry,
    StorageRequest,
    StorageRouteMissing,
    StorageRouteUnavailable,
    StorageRouter,
)


def _task_runtime(tmp_path):
    store = WorkflowRunStore(str(tmp_path / "tasks.sqlite3"))
    return TaskRuntime(store, authorize=lambda actor, action, task_id: True)


def test_task_runtime_adapter_registers_facade_not_raw_sqlite_store(tmp_path):
    runtime = _task_runtime(tmp_path)
    registry = StorageRegistry()
    registration = register_task_runtime_storage(
        registry, runtime, approved=True, healthy=True,
    )

    resolved = StorageRouter(registry).route(StorageRequest(
        StorageDomain.TASK_LIFECYCLE,
        DataClassification.LOCAL_ONLY,
        StorageOperation.READ,
        owner_id="owner-1",
    ))

    assert registration.repository is runtime
    assert resolved.repository is runtime
    assert resolved.repository is not runtime.store
    assert resolved.backend == "sqlite"
    assert resolved.locality is DataLocality.LOCAL
    assert resolved.owner_id == "owner-1"


def test_task_runtime_adapter_defaults_to_not_approved_and_not_healthy(tmp_path):
    runtime = _task_runtime(tmp_path)
    registry = StorageRegistry()
    register_task_runtime_storage(registry, runtime)

    with pytest.raises(StorageRouteUnavailable, match="not_approved"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.TASK_LIFECYCLE,
            DataClassification.LOCAL_ONLY,
            StorageOperation.READ,
            owner_id="owner-1",
        ))


def test_task_runtime_adapter_does_not_claim_cloud_storage(tmp_path):
    runtime = _task_runtime(tmp_path)
    registry = StorageRegistry()
    register_task_runtime_storage(registry, runtime, approved=True, healthy=True)

    with pytest.raises(StorageRouteMissing):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.TASK_LIFECYCLE,
            DataClassification.CLOUD_ONLY,
            StorageOperation.READ,
            owner_id="owner-1",
        ))


def test_task_runtime_adapter_exposes_only_supported_facade_operations(tmp_path):
    runtime = _task_runtime(tmp_path)
    registry = StorageRegistry()
    register_task_runtime_storage(registry, runtime, approved=True, healthy=True)

    with pytest.raises(StorageRouteUnavailable, match="lacks_requested_capability"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.TASK_LIFECYCLE,
            DataClassification.LOCAL_ONLY,
            StorageOperation.DELETE,
            owner_id="owner-1",
        ))


from core.postgres_owner_operation_coordinator import PostgresOwnerOperationCoordinator
from core.storage_composition import register_owner_coordinator_storage


def _coordinator_without_opening_pool():
    # Test the concrete facade contract without opening a real PostgreSQL pool.
    return object.__new__(PostgresOwnerOperationCoordinator)


def test_owner_coordinator_adapter_registers_cloud_service_facade():
    coordinator = _coordinator_without_opening_pool()
    registry = StorageRegistry()
    registration = register_owner_coordinator_storage(
        registry, coordinator, approved=True, healthy=True,
    )
    resolved = StorageRouter(registry).route(StorageRequest(
        StorageDomain.OWNER_COORDINATION,
        DataClassification.CLOUD_ONLY,
        StorageOperation.COORDINATE,
        owner_id="owner-1",
    ))
    assert registration.repository is coordinator
    assert resolved.repository is coordinator
    assert resolved.backend == "postgres"
    assert resolved.locality is DataLocality.CLOUD


def test_owner_coordinator_adapter_defaults_to_denied():
    registry = StorageRegistry()
    register_owner_coordinator_storage(registry, _coordinator_without_opening_pool())
    with pytest.raises(StorageRouteUnavailable, match="not_approved"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.OWNER_COORDINATION,
            DataClassification.CLOUD_ONLY,
            StorageOperation.READ,
            owner_id="owner-1",
        ))


def test_owner_coordinator_adapter_rejects_local_only():
    registry = StorageRegistry()
    register_owner_coordinator_storage(
        registry, _coordinator_without_opening_pool(), approved=True, healthy=True,
    )
    with pytest.raises(StorageRouteMissing):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.OWNER_COORDINATION,
            DataClassification.LOCAL_ONLY,
            StorageOperation.READ,
            owner_id="owner-1",
        ))


def test_owner_coordinator_adapter_requires_concrete_service():
    with pytest.raises(TypeError, match="PostgresOwnerOperationCoordinator"):
        register_owner_coordinator_storage(StorageRegistry(), object())


from core.conversation_store import ConversationStore
from core.storage_composition import register_conversation_storage


def test_conversation_adapter_registers_sqlite_as_local(tmp_path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    registry = StorageRegistry()
    registration = register_conversation_storage(
        registry, store, approved=True, healthy=True,
    )
    resolved = StorageRouter(registry).route(StorageRequest(
        StorageDomain.CONVERSATION,
        DataClassification.LOCAL_ONLY,
        StorageOperation.READ,
        owner_id="owner-1",
    ))
    assert registration.repository is store
    assert resolved.repository is store
    assert resolved.backend == "sqlite"
    assert resolved.locality is DataLocality.LOCAL


def test_conversation_adapter_registers_postgres_as_cloud():
    # The adapter consumes an existing store. This verifies backend selection
    # without opening a PostgreSQL pool or asserting database health.
    try:
        from core.postgres_conversation_store import PostgresConversationStore
    except ImportError:
        pytest.skip("PostgreSQL storage extra is not installed")
    store = object.__new__(PostgresConversationStore)
    registry = StorageRegistry()
    registration = register_conversation_storage(
        registry, store, approved=True, healthy=True,
    )
    resolved = StorageRouter(registry).route(StorageRequest(
        StorageDomain.CONVERSATION,
        DataClassification.CLOUD_ONLY,
        StorageOperation.READ,
        owner_id="owner-1",
    ))
    assert registration.repository is store
    assert resolved.repository is store
    assert resolved.backend == "postgres"
    assert resolved.locality is DataLocality.CLOUD


def test_conversation_adapter_defaults_to_not_approved(tmp_path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    registry = StorageRegistry()
    register_conversation_storage(registry, store)
    with pytest.raises(StorageRouteUnavailable, match="not_approved"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.CONVERSATION,
            DataClassification.LOCAL_ONLY,
            StorageOperation.READ,
            owner_id="owner-1",
        ))


def test_conversation_adapter_does_not_claim_delete(tmp_path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    registry = StorageRegistry()
    register_conversation_storage(registry, store, approved=True, healthy=True)
    with pytest.raises(StorageRouteUnavailable, match="lacks_requested_capability"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.CONVERSATION,
            DataClassification.LOCAL_ONLY,
            StorageOperation.DELETE,
            owner_id="owner-1",
        ))


def test_conversation_adapter_rejects_unknown_store_implementation():
    with pytest.raises(TypeError, match="ConversationStore"):
        register_conversation_storage(StorageRegistry(), object())


from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository
from core.storage_composition import register_knowledge_storage


def test_knowledge_adapter_registers_authorized_repository_facade():
    # Avoid opening a DB; the adapter accepts only the concrete trusted service.
    repository = object.__new__(KnowledgeGenerationRepository)
    registry = StorageRegistry()
    registration = register_knowledge_storage(
        registry, repository, approved=True, healthy=True,
    )
    resolved = StorageRouter(registry).route(StorageRequest(
        StorageDomain.KNOWLEDGE,
        DataClassification.LOCAL_ONLY,
        StorageOperation.SEARCH,
        owner_id="owner-1",
    ))
    assert registration.repository is repository
    assert resolved.repository is repository
    assert resolved.backend == "sqlite"
    assert resolved.locality is DataLocality.LOCAL


def test_knowledge_adapter_defaults_to_denied():
    repository = object.__new__(KnowledgeGenerationRepository)
    registry = StorageRegistry()
    register_knowledge_storage(registry, repository)
    with pytest.raises(StorageRouteUnavailable, match="not_approved"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.KNOWLEDGE,
            DataClassification.LOCAL_ONLY,
            StorageOperation.READ,
            owner_id="owner-1",
        ))


def test_knowledge_adapter_does_not_claim_delete():
    repository = object.__new__(KnowledgeGenerationRepository)
    registry = StorageRegistry()
    register_knowledge_storage(registry, repository, approved=True, healthy=True)
    with pytest.raises(StorageRouteUnavailable, match="lacks_requested_capability"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.KNOWLEDGE,
            DataClassification.LOCAL_ONLY,
            StorageOperation.DELETE,
            owner_id="owner-1",
        ))


def test_knowledge_adapter_rejects_unknown_repository():
    with pytest.raises(TypeError, match="KnowledgeGenerationRepository"):
        register_knowledge_storage(StorageRegistry(), object())


from automation.agent_coordinator import SpecialistAgentCoordinator
from core.storage_composition import register_specialist_control_storage


def test_specialist_control_adapter_registers_coordinator_facade():
    # The concrete facade check is isolated from database/process startup.
    coordinator = object.__new__(SpecialistAgentCoordinator)
    registry = StorageRegistry()
    registration = register_specialist_control_storage(
        registry, coordinator, approved=True, healthy=True,
    )
    resolved = StorageRouter(registry).route(StorageRequest(
        StorageDomain.SPECIALIST_CONTROL,
        DataClassification.LOCAL_ONLY,
        StorageOperation.COORDINATE,
        owner_id="owner-1",
    ))
    assert registration.repository is coordinator
    assert resolved.repository is coordinator
    assert resolved.backend == "sqlite"
    assert resolved.locality is DataLocality.LOCAL


def test_specialist_control_adapter_defaults_to_denied():
    registry = StorageRegistry()
    register_specialist_control_storage(
        registry, object.__new__(SpecialistAgentCoordinator),
    )
    with pytest.raises(StorageRouteUnavailable, match="not_approved"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.SPECIALIST_CONTROL,
            DataClassification.LOCAL_ONLY,
            StorageOperation.READ,
            owner_id="owner-1",
        ))


def test_specialist_control_adapter_rejects_non_coordinator():
    with pytest.raises(TypeError, match="SpecialistAgentCoordinator"):
        register_specialist_control_storage(StorageRegistry(), object())
