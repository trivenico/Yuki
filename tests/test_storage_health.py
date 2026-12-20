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


def test_withdraw_waits_for_inflight_probe_then_keeps_route_unhealthy():
    from threading import Event, Thread

    registry, request = _registered_route()
    controller = StorageHealthController(registry)
    probe_started = Event()
    allow_probe_to_finish = Event()
    withdraw_finished = Event()

    def blocking_probe():
        probe_started.set()
        assert allow_probe_to_finish.wait(timeout=2)
        return True

    controller.register_probe("conversation", blocking_probe)
    check_thread = Thread(target=lambda: controller.check("conversation"))
    check_thread.start()
    assert probe_started.wait(timeout=2)

    def withdraw():
        controller.withdraw("conversation")
        withdraw_finished.set()

    withdraw_thread = Thread(target=withdraw)
    withdraw_thread.start()
    assert not withdraw_finished.wait(timeout=0.05)
    allow_probe_to_finish.set()
    check_thread.join(timeout=2)
    withdraw_thread.join(timeout=2)

    assert not check_thread.is_alive()
    assert not withdraw_thread.is_alive()
    assert withdraw_finished.is_set()
    with pytest.raises(StorageRouteUnavailable, match="not_healthy"):
        StorageRouter(registry).route(request)


def test_register_probe_requires_canonical_route_id_and_unique_probe():
    registry, _ = _registered_route()
    controller = StorageHealthController(registry)
    with pytest.raises(ValueError, match="invalid_storage_route_id"):
        controller.register_probe(" conversation", lambda: True)
    controller.register_probe("conversation", lambda: True)
    with pytest.raises(ValueError, match="already_registered"):
        controller.register_probe("conversation", lambda: True)


def test_health_snapshot_tracks_check_and_withdrawal():
    registry, _ = _registered_route()
    controller = StorageHealthController(registry)
    controller.register_probe("conversation", lambda: True)
    initial = controller.snapshot()
    assert len(initial) == 1
    assert initial[0].healthy is False
    assert initial[0].reason == "not_checked"
    checked = controller.check("conversation")
    assert checked.healthy is True
    assert controller.snapshot() == (checked,)
    controller.withdraw("conversation")
    withdrawn = controller.snapshot()
    assert withdrawn[0].healthy is False
    assert withdrawn[0].reason == "withdrawn"


def test_production_composition_monitors_actual_conversation_and_auth_stores(tmp_path):
    from core.auth import BuiltInAuthService
    from core.conversation_store import ConversationStore
    from core.storage_health_composition import build_conversation_storage_health_supervisor

    store = ConversationStore(tmp_path / "conversation.sqlite3")
    auth = BuiltInAuthService(str(tmp_path / "auth.sqlite3"))
    supervisor = build_conversation_storage_health_supervisor(store, auth, interval_seconds=30)
    assert supervisor.snapshot() == ()
    results = supervisor.start()
    assert len(results) == 2
    assert {item.route_id for item in results} == {
        "conversation-primary-health", "authentication-primary-health",
    }
    assert all(item.healthy is True for item in results)
    registrations = supervisor._controller._registry._registrations
    conversation = registrations["conversation-primary-health"]
    assert conversation.repository is store
    assert conversation.backend == "sqlite"
    assert conversation.locality is DataLocality.LOCAL
    assert conversation.approved is False
    assert conversation.capabilities == frozenset({StorageOperation.READ})
    authentication = registrations["authentication-primary-health"]
    assert authentication.repository is auth
    assert authentication.domain is StorageDomain.AUTHENTICATION
    assert authentication.approved is False
    assert authentication.capabilities == frozenset({StorageOperation.READ})
    assert supervisor.stop(timeout_seconds=2) is True


def test_optional_task_and_specialist_dependencies_are_probed_when_configured(tmp_path):
    from automation.agent_coordinator import SpecialistAgentCoordinator
    from automation.task_runtime import TaskRuntime
    from automation.workflow_store import WorkflowRunStore
    from core.storage_health_composition import build_conversation_storage_health_supervisor
    from core.auth import BuiltInAuthService
    from core.conversation_store import ConversationStore

    auth = BuiltInAuthService(str(tmp_path / "auth.sqlite3"))
    conversations = ConversationStore(tmp_path / "conversation.sqlite3")
    workflow_store = WorkflowRunStore(str(tmp_path / "workflow.sqlite3"))
    task_runtime = TaskRuntime(workflow_store, authorize=lambda *_args: False)
    coordinator = SpecialistAgentCoordinator(
        task_runtime, str(tmp_path / "specialist.sqlite3"), (),
        authorize=lambda *_args: True,
    )
    supervisor = build_conversation_storage_health_supervisor(
        conversations, auth, task_runtime=task_runtime,
        specialist_coordinator=coordinator,
    )
    results = supervisor.start()
    assert len(results) == 4
    assert all(result.healthy is True for result in results)
    assert {result.route_id for result in results} == {
        "conversation-primary-health", "authentication-primary-health",
        "task-lifecycle-primary-health", "specialist-control-primary-health",
    }
    registrations = supervisor._controller._registry._registrations
    assert registrations["task-lifecycle-primary-health"].repository is workflow_store
    assert registrations["specialist-control-primary-health"].repository is coordinator
    assert all(item.approved is False for item in registrations.values())
    assert supervisor.stop(timeout_seconds=2) is True


def test_auth_service_probe_executes_read_only_select_one(tmp_path):
    from core.auth import BuiltInAuthService
    from core.storage_health import sqlite_auth_service_probe

    auth = BuiltInAuthService(str(tmp_path / "auth.sqlite3"))
    assert sqlite_auth_service_probe(auth)() is True


def test_auth_service_probe_rejects_unknown_service():
    from core.storage_health import sqlite_auth_service_probe

    with pytest.raises(TypeError, match="builtin_auth_service"):
        sqlite_auth_service_probe(object())


def test_production_composition_rejects_unknown_dependencies(tmp_path):
    from core.auth import BuiltInAuthService
    from core.storage_health_composition import build_conversation_storage_health_supervisor

    auth = BuiltInAuthService(str(tmp_path / "auth.sqlite3"))
    with pytest.raises(TypeError, match="unsupported_conversation_store"):
        build_conversation_storage_health_supervisor(object(), auth)
    from core.conversation_store import ConversationStore
    store = ConversationStore(tmp_path / "conversation.sqlite3")
    with pytest.raises(TypeError, match="unsupported_auth_service"):
        build_conversation_storage_health_supervisor(store, object())
