import pytest

from automation.specialist_worker_supervisor import SpecialistWorkerSupervisor
from automation.task_runtime import TaskRecoveryCallback
from automation.worker_service import (
    build_configured_supervisor,
    parse_active_approval_requirement,
    parse_execution_mode,
)


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, "direct"),
        ("direct", "direct"),
        (" gate_first ", "gate_first"),
    ],
)
def test_parse_execution_mode(value, expected):
    assert parse_execution_mode(value) == expected


@pytest.mark.parametrize("value", ["", "DIRECT", "fallback", "gate-first", "direct;gate_first"])
def test_parse_execution_mode_rejects_unknown_values(value):
    with pytest.raises(ValueError):
        parse_execution_mode(value)


def _callback(runtime=None):
    callback = object.__new__(TaskRecoveryCallback)
    object.__setattr__(callback, "runtime", runtime if runtime is not None else object())
    object.__setattr__(callback, "actor_id", "recovery-service")
    object.__setattr__(callback, "limit", 50)
    return callback


def test_direct_mode_preserves_operator_factory_result():
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.workers = ()
    supervisor.recovery_callback = _callback()
    assert build_configured_supervisor(lambda: supervisor, "direct") is supervisor


def test_worker_service_rejects_supervisor_without_recovery_callback():
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    with pytest.raises(ValueError, match="TaskRuntime recovery callback"):
        build_configured_supervisor(lambda: supervisor, "direct")


def test_worker_service_rejects_non_callable_recovery_callback():
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.recovery_callback = []
    with pytest.raises(ValueError, match="TaskRuntime recovery callback"):
        build_configured_supervisor(lambda: supervisor, "direct")



def test_worker_service_rejects_untyped_callable():
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.workers = ()
    supervisor.recovery_callback = lambda: []
    with pytest.raises(ValueError, match="TaskRuntime recovery callback"):
        build_configured_supervisor(lambda: supervisor, "direct")


def test_worker_service_rejects_recovery_runtime_mismatch():
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.recovery_callback = _callback()
    worker = type("Worker", (), {"runtime": object()})()
    registered = type("Registered", (), {"worker": worker})()
    supervisor.workers = (registered,)
    with pytest.raises(ValueError, match="share one TaskRuntime"):
        build_configured_supervisor(lambda: supervisor, "direct")


def test_gate_first_mode_rejects_wrong_factory_return_before_startup():
    with pytest.raises(TypeError):
        build_configured_supervisor(lambda: object(), "gate_first")


def test_factory_must_be_callable():
    with pytest.raises(TypeError):
        build_configured_supervisor(None, "direct")


def test_unsupported_mode_never_invokes_factory():
    called = []
    with pytest.raises(ValueError):
        build_configured_supervisor(lambda: called.append(True), "fallback")
    assert called == []

def test_preflight_failure_closes_factory_supervisor_and_preserves_error():
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    closed = []
    supervisor.close = lambda: closed.append(True)

    with pytest.raises(ValueError, match="TaskRuntime recovery callback"):
        build_configured_supervisor(lambda: supervisor, "direct")

    assert closed == [True]


def test_preflight_cleanup_failure_does_not_mask_validation_error():
    supervisor = object.__new__(SpecialistWorkerSupervisor)

    def fail_close():
        raise OSError("cleanup detail must not replace validation failure")

    supervisor.close = fail_close
    with pytest.raises(ValueError, match="TaskRuntime recovery callback") as caught:
        build_configured_supervisor(lambda: supervisor, "direct")

    assert isinstance(caught.value, ValueError)


def test_gate_first_validation_failure_closes_factory_supervisor():
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.workers = ()
    supervisor.recovery_callback = _callback()
    closed = []
    supervisor.close = lambda: closed.append(True)

    with pytest.raises(RuntimeError, match="at least one registered worker"):
        build_configured_supervisor(lambda: supervisor, "gate_first")

    assert closed == [True]



@pytest.mark.parametrize(
    "value,expected",
    [
        (None, False),
        ("false", False),
        ("0", False),
        (" yes ", True),
        ("TRUE", True),
        ("on", True),
    ],
)
def test_parse_active_approval_requirement(value, expected):
    assert parse_active_approval_requirement(value) is expected


@pytest.mark.parametrize("value", ["enabled", "sometimes", "2"])
def test_parse_active_approval_requirement_rejects_ambiguous_values(value):
    with pytest.raises(ValueError, match="YUKI_REQUIRE_ACTIVE_APPROVAL_SESSIONS"):
        parse_active_approval_requirement(value)


def test_worker_service_can_require_transactional_approval_session_fencing(tmp_path):
    database = tmp_path / "shared.sqlite3"
    database.touch()
    runtime = type(
        "Runtime",
        (),
        {"store": type(
            "Store",
            (),
            {
                "require_active_approval_sessions": True,
                "database_path": str(database),
            },
        )()},
    )()
    registered = type(
        "Registered",
        (),
        {
            "worker": type("Worker", (), {"runtime": runtime})(),
            "registry": type("Registry", (), {"database_path": str(database)})(),
        },
    )()
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.workers = (registered,)
    supervisor.recovery_callback = _callback(runtime)

    assert build_configured_supervisor(
        lambda: supervisor,
        "direct",
        require_active_approval_sessions=True,
    ) is supervisor


def test_worker_service_rejects_split_registry_database_before_startup(tmp_path):
    workflow_database = tmp_path / "workflow.sqlite3"
    registry_database = tmp_path / "registry.sqlite3"
    workflow_database.touch()
    registry_database.touch()
    runtime = type(
        "Runtime",
        (),
        {"store": type(
            "Store",
            (),
            {
                "require_active_approval_sessions": True,
                "database_path": str(workflow_database),
            },
        )()},
    )()
    registered = type(
        "Registered",
        (),
        {
            "worker": type("Worker", (), {"runtime": runtime})(),
            "registry": type("Registry", (), {"database_path": str(registry_database)})(),
        },
    )()
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.workers = (registered,)
    supervisor.recovery_callback = _callback(runtime)
    closed = []
    supervisor.close = lambda: closed.append(True)

    with pytest.raises(ValueError, match="same SQLite database"):
        build_configured_supervisor(
            lambda: supervisor,
            "direct",
            require_active_approval_sessions=True,
        )

    assert closed == [True]


def test_worker_service_rejects_runtime_without_transactional_approval_session_fencing():
    runtime = type(
        "Runtime",
        (),
        {"store": type("Store", (), {"require_active_approval_sessions": False})()},
    )()
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.workers = (type(
        "Registered",
        (),
        {"worker": type("Worker", (), {"runtime": runtime})()},
    )(),)
    supervisor.recovery_callback = _callback(runtime)
    closed = []
    supervisor.close = lambda: closed.append(True)

    with pytest.raises(ValueError, match="active approval-session checks"):
        build_configured_supervisor(
            lambda: supervisor,
            "direct",
            require_active_approval_sessions=True,
        )

    assert closed == [True]


def test_strict_authenticated_runtime_is_enforced_through_real_worker_supervisor(tmp_path):
    from core.auth import BuiltInAuthService
    from automation.authenticated_task_runtime import build_authenticated_task_runtime
    from automation.registered_specialist_worker import RegisteredSpecialistWorker
    from automation.specialist_worker import SpecialistTaskWorker
    from automation.worker_registry import WorkerRegistry

    auth = BuiltInAuthService(str(tmp_path / "shared.sqlite3"))
    owner = auth.bootstrap_admin("owner.user", "Correct horse battery staple 9!")
    approval_session = auth.authenticate(
        "owner.user", "Correct horse battery staple 9!",
    )
    grants = {
        owner.user_id: frozenset({"task:create", "task:approve", "task:read"}),
        "worker-service": frozenset({
            "task:lease:renew", "task:complete", "task:fail",
            "task:recover", "task:owner:override",
        }),
    }

    def authorize(actor, action, _task_id):
        return action in grants.get(actor, frozenset())

    runtime = build_authenticated_task_runtime(auth, authorize=authorize)
    task = runtime.enqueue(
        actor_id=owner.user_id,
        idempotency_key="strict-supervisor-revocation",
        name="approval-protected-task",
        steps=[{
            "name": "publish",
            "action": "emit",
            "argument": "release",
            "requires_approval": True,
        }],
    )
    approved = runtime.approve(
        actor_id=owner.user_id,
        task_id=task.task_id,
        session_id=approval_session.token,
        expected_version=task.version,
    )

    worker = SpecialistTaskWorker(
        runtime,
        worker_id="strict-worker",
        service_actor_id="worker-service",
        handlers={"research": lambda _request: "unused"},
    )
    registered = RegisteredSpecialistWorker(
        worker, WorkerRegistry(auth.database_path),
    )
    supervisor = SpecialistWorkerSupervisor(
        [registered],
        recovery_callback=runtime.build_recovery_callback("worker-service"),
    )
    configured = build_configured_supervisor(
        lambda: supervisor,
        "direct",
        require_active_approval_sessions=True,
    )
    assert configured is supervisor

    try:
        assert auth.revoke_session(approval_session.token) is True
        # Exercise the registered worker's actual claim path after the service
        # preflight, not only WorkflowRunStore.claim_next in isolation.
        assert registered.run_once() is None
        current = runtime.store.get(task.task_id)
        assert current is not None
        assert current.state == "queued"
        assert current.version == approved.version
    finally:
        supervisor.close()


# Coordinator composition preflight regression coverage.
def test_coordinator_runtime_mismatch_is_rejected_and_supervisor_closed():
    runtime = object()
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.workers = ()
    supervisor.recovery_callback = _callback(runtime)
    supervisor.coordinator = type('Coordinator', (), {'runtime': object()})()
    closed = []
    supervisor.close = lambda: closed.append(True)
    with pytest.raises(ValueError, match='coordinator.*share one TaskRuntime'):
        build_configured_supervisor(lambda: supervisor, 'direct')
    assert closed == [True]


def test_coordinator_runtime_match_is_accepted():
    runtime = object()
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    worker = type('Worker', (), {'runtime': runtime})()
    supervisor.workers = (type('Registered', (), {'worker': worker})(),)
    supervisor.recovery_callback = _callback(runtime)
    supervisor.coordinator = type('Coordinator', (), {'runtime': runtime})()
    assert build_configured_supervisor(lambda: supervisor, 'direct') is supervisor
