import pytest

from core.storage_health import StorageHealthController
from core.storage_routing import (
    DataClassification, DataLocality, StorageDomain, StorageOperation,
    StorageRegistration, StorageRegistry, StorageRequest, StorageRouteUnavailable,
    StorageRouter,
)


def _registered_route():
    registry = StorageRegistry()
    registry.register(StorageRegistration(
        route_id="conversation", domain=StorageDomain.CONVERSATION,
        service="conversation_repository", backend="sqlite",
        locality=DataLocality.LOCAL, repository=object(),
        capabilities=frozenset({StorageOperation.READ}),
        approved=True, healthy=True,
    ))
    request = StorageRequest(
        StorageDomain.CONVERSATION, DataClassification.LOCAL_ONLY,
        StorageOperation.READ, owner_id="owner-1",
    )
    return registry, request


def test_probe_must_succeed_before_route_is_available():
    registry, request = _registered_route()
    controller = StorageHealthController(registry)
    controller.register_probe("conversation", lambda: True)
    with pytest.raises(StorageRouteUnavailable, match="not_healthy"):
        StorageRouter(registry).route(request)
    result = controller.check("conversation")
    assert result.healthy is True
    assert result.reason == "probe_ok"
    assert StorageRouter(registry).route(request).route_id == "conversation"


def test_probe_exception_marks_route_unhealthy():
    registry, request = _registered_route()
    controller = StorageHealthController(registry)
    controller.register_probe("conversation", lambda: (_ for _ in ()).throw(OSError("offline")))
    result = controller.check("conversation")
    assert result.healthy is False
    assert result.reason == "probe_failed"
    with pytest.raises(StorageRouteUnavailable, match="not_healthy"):
        StorageRouter(registry).route(request)


def test_non_boolean_probe_result_fails_closed():
    registry, request = _registered_route()
    controller = StorageHealthController(registry)
    controller.register_probe("conversation", lambda: 1)
    result = controller.check("conversation")
    assert result.healthy is False
    assert result.reason == "probe_result_not_boolean"
    with pytest.raises(StorageRouteUnavailable):
        StorageRouter(registry).route(request)


def test_withdraw_makes_route_unavailable_without_revoking_approval():
    registry, request = _registered_route()
    controller = StorageHealthController(registry)
    controller.register_probe("conversation", lambda: True)
    controller.check("conversation")
    controller.withdraw("conversation")
    with pytest.raises(KeyError, match="probe_not_registered"):
        controller.check("conversation")
    with pytest.raises(StorageRouteUnavailable, match="not_healthy"):
        StorageRouter(registry).route(request)
    assert registry._registrations["conversation"].approved is True


def test_missing_probe_is_not_silently_healthy():
    registry, _ = _registered_route()
    controller = StorageHealthController(registry)
    with pytest.raises(KeyError, match="probe_not_registered"):
        controller.check("conversation")


def test_sqlite_conversation_probe_executes_read_only_select_one(tmp_path):
    from core.conversation_store import ConversationStore
    from core.storage_health import sqlite_conversation_store_probe

    store = ConversationStore(tmp_path / "conversation.sqlite3")
    probe = sqlite_conversation_store_probe(store)
    assert probe() is True
    assert store.list_conversations(owner_id="owner-1") == []


def test_sqlite_workflow_probe_executes_read_only_select_one(tmp_path):
    from automation.workflow_store import WorkflowRunStore
    from core.storage_health import sqlite_workflow_store_probe

    store = WorkflowRunStore(str(tmp_path / "workflow.sqlite3"))
    probe = sqlite_workflow_store_probe(store)
    assert probe() is True


def test_sqlite_probes_reject_untrusted_store_implementations():
    from core.storage_health import (
        sqlite_conversation_store_probe, sqlite_workflow_store_probe,
    )

    with pytest.raises(TypeError, match="concrete_sqlite_conversation_store"):
        sqlite_conversation_store_probe(object())
    with pytest.raises(TypeError, match="concrete_sqlite_workflow_store"):
        sqlite_workflow_store_probe(object())


def test_postgres_probe_uses_owned_pool_and_select_one():
    from core.postgres_owner_operation_coordinator import PostgresOwnerOperationCoordinator
    from core.storage_health import postgres_owner_coordinator_probe

    class Result:
        def fetchone(self):
            return {"value": 1}

    class Connection:
        def __init__(self):
            self.statements = []

        def execute(self, statement):
            self.statements.append(statement)
            return Result()

    class ConnectionContext:
        def __init__(self, connection):
            self.connection_value = connection

        def __enter__(self):
            return self.connection_value

        def __exit__(self, *args):
            return False

    class Pool:
        def __init__(self):
            self.connection_value = Connection()

        def connection(self):
            return ConnectionContext(self.connection_value)

    coordinator = object.__new__(PostgresOwnerOperationCoordinator)
    coordinator._pool = Pool()
    probe = postgres_owner_coordinator_probe(coordinator)
    assert probe() is True
    assert coordinator._pool.connection_value.statements == ["SELECT 1"]


def test_postgres_probe_rejects_non_coordinator():
    from core.storage_health import postgres_owner_coordinator_probe

    with pytest.raises(TypeError, match="postgres_owner_operation_coordinator"):
        postgres_owner_coordinator_probe(object())
