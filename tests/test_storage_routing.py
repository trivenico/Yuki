import pytest

from core.storage_routing import (
    DataClassification,
    DataLocality,
    StorageDomain,
    StorageOperation,
    StorageRegistration,
    StorageRegistry,
    StorageRequest,
    StorageRouteConflict,
    StorageRouteMissing,
    StorageRouteUnavailable,
    StorageRouter,
)


class Repository:
    pass


def registration(domain, backend, service, locality=DataLocality.LOCAL, *, device_id=None, approved=True, healthy=True, capabilities=None, route_id="primary"):
    return StorageRegistration(
        route_id=route_id,
        domain=domain,
        service=service,
        backend=backend,
        locality=locality,
        repository=Repository(),
        capabilities=frozenset(capabilities or {StorageOperation.READ, StorageOperation.WRITE}),
        approved=approved,
        device_id=device_id,
        healthy=healthy,
    )


def request(domain, operation=StorageOperation.READ, classification=DataClassification.LOCAL_ONLY, *, owner="owner-1", device=None):
    return StorageRequest(domain, classification, operation, owner, device)


def test_authentication_domain_is_local_read_only_and_not_owner_scoped():
    registry = StorageRegistry()
    registry.register(registration(
        StorageDomain.AUTHENTICATION, "sqlite", "authentication_service",
        capabilities={StorageOperation.READ},
    ))
    result = StorageRouter(registry).route(StorageRequest(
        StorageDomain.AUTHENTICATION, DataClassification.LOCAL_ONLY,
        StorageOperation.READ,
    ))
    assert result.backend == "sqlite"
    assert result.owner_id is None
    with pytest.raises(ValueError, match="owner_id_not_applicable"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.AUTHENTICATION, DataClassification.LOCAL_ONLY,
            StorageOperation.READ, owner_id="owner-1",
        ))
    with pytest.raises(ValueError, match="storage_registration_exposes_unsupported_operation"):
        StorageRegistry().register(registration(
            StorageDomain.AUTHENTICATION, "sqlite", "authentication_service",
        ))


def test_task_lifecycle_resolves_only_to_its_sqlite_owner():
    registry = StorageRegistry()
    item = registration(StorageDomain.TASK_LIFECYCLE, "sqlite", "task_runtime")
    registry.register(item)
    result = StorageRouter(registry).route(request(StorageDomain.TASK_LIFECYCLE))
    assert result.route_id == "primary"
    assert result.backend == "sqlite"
    assert result.owner_id == "owner-1"


def test_postgres_owner_coordination_rejects_sqlite_registration():
    registry = StorageRegistry()
    invalid = registration(StorageDomain.OWNER_COORDINATION, "sqlite", "owner_coordinator")
    with pytest.raises(ValueError, match="storage_registration_violates_domain_contract"):
        registry.register(invalid)


def test_cloud_only_never_falls_back_to_local_repository():
    registry = StorageRegistry()
    registry.register(registration(StorageDomain.CONVERSATION, "sqlite", "conversation_repository"))
    with pytest.raises(StorageRouteMissing, match="no_repository_matches"):
        StorageRouter(registry).route(request(
            StorageDomain.CONVERSATION, classification=DataClassification.CLOUD_ONLY
        ))


def test_local_only_rejects_cloud_repository():
    registry = StorageRegistry()
    registry.register(registration(
        StorageDomain.CONVERSATION, "postgres", "conversation_repository",
        locality=DataLocality.CLOUD,
    ))
    with pytest.raises(StorageRouteMissing):
        StorageRouter(registry).route(request(StorageDomain.CONVERSATION))


def test_this_device_only_requires_exact_device_match():
    registry = StorageRegistry()
    registry.register(registration(
        StorageDomain.DEVICE_INFERENCE, "device_local", "device_inference",
        locality=DataLocality.DEVICE, device_id="windows-1",
        capabilities={StorageOperation.EXECUTE}, route_id="windows",
    ))
    router = StorageRouter(registry)
    with pytest.raises(ValueError, match="this_device_only_requires_canonical_target_device"):
        router.route(StorageRequest(
            StorageDomain.DEVICE_INFERENCE, DataClassification.THIS_DEVICE_ONLY,
            StorageOperation.EXECUTE, owner_id="owner-1",
        ))
    result = router.route(StorageRequest(
        StorageDomain.DEVICE_INFERENCE, DataClassification.THIS_DEVICE_ONLY,
        StorageOperation.EXECUTE, owner_id="owner-1", target_device_id="windows-1",
    ))
    assert result.device_id == "windows-1"


def test_unhealthy_repository_fails_closed_without_fallback():
    registry = StorageRegistry()
    registry.register(registration(
        StorageDomain.TASK_LIFECYCLE, "sqlite", "task_runtime", healthy=False
    ))
    with pytest.raises(StorageRouteUnavailable, match="not_healthy"):
        StorageRouter(registry).route(request(StorageDomain.TASK_LIFECYCLE))


def test_registry_rejects_two_authoritative_repositories_for_same_domain():
    registry = StorageRegistry()
    registry.register(registration(StorageDomain.KNOWLEDGE, "sqlite", "knowledge_core"))
    with pytest.raises(StorageRouteConflict, match="already_registered"):
        registry.register(registration(
            StorageDomain.KNOWLEDGE, "sqlite", "knowledge_core", route_id="secondary"
        ))


def test_unapproved_repository_is_not_resolved():
    registry = StorageRegistry()
    registry.register(registration(
        StorageDomain.TASK_LIFECYCLE, "sqlite", "task_runtime", approved=False
    ))
    with pytest.raises(StorageRouteUnavailable, match="not_approved"):
        StorageRouter(registry).route(request(StorageDomain.TASK_LIFECYCLE))


def test_repository_must_explicitly_expose_requested_operation():
    registry = StorageRegistry()
    registry.register(registration(
        StorageDomain.TASK_LIFECYCLE, "sqlite", "task_runtime",
        capabilities={StorageOperation.READ},
    ))
    with pytest.raises(StorageRouteUnavailable, match="lacks_requested_capability"):
        StorageRouter(registry).route(request(
            StorageDomain.TASK_LIFECYCLE, operation=StorageOperation.WRITE
        ))


def test_device_registry_allows_distinct_device_routes_but_not_duplicate_device():
    registry = StorageRegistry()
    registry.register(registration(
        StorageDomain.DEVICE_INFERENCE, "device_local", "device_inference",
        locality=DataLocality.DEVICE, device_id="windows-1",
        capabilities={StorageOperation.EXECUTE}, route_id="windows",
    ))
    registry.register(registration(
        StorageDomain.DEVICE_INFERENCE, "device_local", "device_inference",
        locality=DataLocality.DEVICE, device_id="oci-worker-1",
        capabilities={StorageOperation.EXECUTE}, route_id="oci",
    ))
    with pytest.raises(StorageRouteConflict, match="device_storage_already_registered"):
        registry.register(registration(
            StorageDomain.DEVICE_INFERENCE, "device_local", "device_inference",
            locality=DataLocality.DEVICE, device_id="windows-1",
            capabilities={StorageOperation.EXECUTE}, route_id="windows-duplicate",
        ))


def test_this_device_only_can_route_owner_memory_to_the_named_device():
    registry = StorageRegistry()
    registry.register(registration(
        StorageDomain.PERSONAL_MEMORY, "encrypted_files", "owner_memory",
        locality=DataLocality.DEVICE, device_id="windows-1",
        capabilities={StorageOperation.READ}, route_id="windows-memory",
    ))
    result = StorageRouter(registry).route(StorageRequest(
        StorageDomain.PERSONAL_MEMORY, DataClassification.THIS_DEVICE_ONLY,
        StorageOperation.READ, owner_id="owner-1", target_device_id="windows-1",
    ))
    assert result.device_id == "windows-1"
    assert result.locality is DataLocality.DEVICE


def test_device_local_backend_cannot_be_registered_as_cloud_storage():
    registry = StorageRegistry()
    with pytest.raises(ValueError, match="device_local_backend_requires_device_locality"):
        registry.register(registration(
            StorageDomain.DEVICE_INFERENCE, "device_local", "device_inference",
            locality=DataLocality.CLOUD, route_id="invalid-device",
        ))


def test_owner_identity_with_surrounding_whitespace_is_rejected():
    registry = StorageRegistry()
    registry.register(registration(StorageDomain.TASK_LIFECYCLE, "sqlite", "task_runtime"))
    with pytest.raises(ValueError, match="owner_id_required"):
        StorageRouter(registry).route(StorageRequest(
            StorageDomain.TASK_LIFECYCLE, DataClassification.LOCAL_ONLY,
            StorageOperation.READ, owner_id=" owner-1 ",
        ))



def test_any_approved_routes_only_to_explicitly_approved_repository():
    registry = StorageRegistry()
    registry.register(registration(
        StorageDomain.CONVERSATION, "sqlite", "conversation_repository",
        locality=DataLocality.LOCAL, approved=True,
    ))
    result = StorageRouter(registry).route(request(
        StorageDomain.CONVERSATION, classification=DataClassification.ANY_APPROVED
    ))
    assert result.route_id == "primary"
    assert result.locality is DataLocality.LOCAL
