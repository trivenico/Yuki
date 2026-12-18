
import pytest
from unittest.mock import patch

from core.storage_health import StorageHealthController
from core.storage_health_supervisor import StorageHealthSupervisor
from core.storage_routing import (
    DataClassification, DataLocality, StorageDomain, StorageOperation,
    StorageRegistration, StorageRegistry, StorageRequest, StorageRouteUnavailable,
    StorageRouter,
)


def _controller_and_route():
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
    return StorageHealthController(registry), StorageRouter(registry), request


def test_supervisor_initially_checks_then_withdraws_on_stop():
    controller, router, request = _controller_and_route()
    calls = []
    supervisor = StorageHealthSupervisor(
        controller, {"conversation": lambda: calls.append("probe") is None},
        interval_seconds=1,
    )
    results = supervisor.start()
    assert len(results) == 1 and results[0].healthy is True
    assert router.route(request).route_id == "conversation"
    assert supervisor.stop(timeout_seconds=2) is True
    with pytest.raises(StorageRouteUnavailable, match="not_healthy"):
        router.route(request)
    assert supervisor.stop() is True


def test_supervisor_fails_closed_on_initial_probe_failure():
    controller, router, request = _controller_and_route()
    supervisor = StorageHealthSupervisor(controller, {"conversation": lambda: False})
    results = supervisor.start()
    assert results[0].healthy is False
    with pytest.raises(StorageRouteUnavailable, match="not_healthy"):
        router.route(request)
    assert supervisor.stop(timeout_seconds=2) is True


def test_supervisor_rejects_invalid_configuration():
    controller, _, _ = _controller_and_route()
    with pytest.raises(ValueError, match="probes_required"):
        StorageHealthSupervisor(controller, {})
    with pytest.raises(ValueError, match="out_of_range"):
        StorageHealthSupervisor(controller, {"conversation": lambda: True}, interval_seconds=0.5)
    with pytest.raises(TypeError, match="numeric"):
        StorageHealthSupervisor(controller, {"conversation": lambda: True}, interval_seconds=True)


def test_supervisor_refuses_restart_after_stop():
    controller, _, _ = _controller_and_route()
    supervisor = StorageHealthSupervisor(controller, {"conversation": lambda: True})
    assert supervisor.start()[0].healthy
    assert supervisor.stop(timeout_seconds=2)
    with pytest.raises(RuntimeError, match="cannot_be_restarted"):
        supervisor.start()


def test_supervisor_withdraws_routes_if_monitor_thread_cannot_start():
    controller, router, request = _controller_and_route()
    supervisor = StorageHealthSupervisor(controller, {"conversation": lambda: True})
    with patch("core.storage_health_supervisor.Thread.start", side_effect=RuntimeError("thread unavailable")):
        with pytest.raises(RuntimeError, match="thread unavailable"):
            supervisor.start()
    with pytest.raises(StorageRouteUnavailable, match="not_healthy"):
        router.route(request)
    assert supervisor.stop() is True


def test_supervisor_periodically_rechecks_registered_routes():
    from threading import Event

    controller, router, request = _controller_and_route()
    second_probe = Event()
    calls = []

    def probe():
        calls.append(True)
        if len(calls) >= 2:
            second_probe.set()
        return True

    supervisor = StorageHealthSupervisor(controller, {"conversation": probe}, interval_seconds=1)
    supervisor.start()
    assert second_probe.wait(3)
    assert len(calls) >= 2
    assert router.route(request).route_id == "conversation"
    assert supervisor.stop(timeout_seconds=2) is True


def test_supervisor_snapshot_exposes_latest_route_health():
    controller, _, _ = _controller_and_route()
    supervisor = StorageHealthSupervisor(controller, {"conversation": lambda: True})
    assert supervisor.snapshot() == ()
    started = supervisor.start()
    assert supervisor.snapshot() == started
    assert supervisor.snapshot()[0].healthy is True
    assert supervisor.stop(timeout_seconds=2) is True
    assert supervisor.snapshot()[0].reason == "withdrawn"


def test_unexpected_monitor_failure_withdraws_all_routes():
    from threading import Event

    controller, router, request = _controller_and_route()
    original_check = controller.check
    original_withdraw = controller.withdraw
    calls = 0
    withdrawn = Event()

    def fail_after_initial_check(route_id):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("registry unavailable")
        return original_check(route_id)

    def observe_withdraw(route_id):
        original_withdraw(route_id)
        withdrawn.set()

    supervisor = StorageHealthSupervisor(
        controller, {"conversation": lambda: True}, interval_seconds=1,
    )
    with patch.object(controller, "check", side_effect=fail_after_initial_check):
        with patch.object(controller, "withdraw", side_effect=observe_withdraw):
            supervisor.start()
            assert withdrawn.wait(3)
            with pytest.raises(StorageRouteUnavailable, match="not_healthy"):
                router.route(request)
            assert supervisor.stop(timeout_seconds=2) is True
    assert controller.snapshot()[0].reason == "withdrawn"
