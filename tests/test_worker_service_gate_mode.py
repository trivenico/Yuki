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


def test_worker_service_can_require_transactional_approval_session_fencing():
    runtime = type(
        "Runtime",
        (),
        {"store": type("Store", (), {"require_active_approval_sessions": True})()},
    )()
    supervisor = object.__new__(SpecialistWorkerSupervisor)
    supervisor.workers = (type(
        "Registered",
        (),
        {"worker": type("Worker", (), {"runtime": runtime})()},
    )(),)
    supervisor.recovery_callback = _callback(runtime)

    assert build_configured_supervisor(
        lambda: supervisor,
        "direct",
        require_active_approval_sessions=True,
    ) is supervisor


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
