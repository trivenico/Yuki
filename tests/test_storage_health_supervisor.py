import time

import pytest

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
