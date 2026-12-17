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
    # Approval is independent of health and remains an explicit policy decision.
    assert registry._registrations["conversation"].approved is True


def test_missing_probe_is_not_silently_healthy():
    registry, _ = _registered_route()
    controller = StorageHealthController(registry)
    with pytest.raises(KeyError, match="probe_not_registered"):
        controller.check("conversation")
