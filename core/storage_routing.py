"""Deterministic, fail-closed repository routing for Yuki.

This module selects an explicitly registered repository. It does not open
connections, execute SQL, infer privacy from prompts, or perform fallback.
The owning service remains responsible for owner authorization and operations.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from threading import RLock
from typing import Any


class StorageRoutingError(RuntimeError):
    """Base error for deterministic storage selection failures."""


class StorageRouteMissing(StorageRoutingError):
    """No repository is registered for the requested data domain."""


class StorageRouteUnavailable(StorageRoutingError):
    """The selected repository is not healthy or lacks an operation."""


class StorageRouteConflict(StorageRoutingError):
    """Registration would create competing authoritative repositories."""


class StorageDomain(str, Enum):
    CONVERSATION = "conversation"
    AUTHENTICATION = "authentication"
    TASK_LIFECYCLE = "task_lifecycle"
    OWNER_COORDINATION = "owner_coordination"
    PERSONAL_MEMORY = "personal_memory"
    KNOWLEDGE = "knowledge"
    SPECIALIST_CONTROL = "specialist_control"
    DEVICE_INFERENCE = "device_inference"
    CACHE = "cache"


class DataLocality(str, Enum):
    LOCAL = "local"
    CLOUD = "cloud"
    DEVICE = "device"


class DataClassification(str, Enum):
    LOCAL_ONLY = "local_only"
    CLOUD_ONLY = "cloud_only"
    THIS_DEVICE_ONLY = "this_device_only"
    ANY_APPROVED = "any_approved"


class StorageOperation(str, Enum):
    READ = "read"
    WRITE = "write"
    SEARCH = "search"
    DELETE = "delete"
    EXECUTE = "execute"
    COORDINATE = "coordinate"
    CACHE = "cache"


@dataclass(frozen=True)
class _DomainContract:
    service: str
    backends: frozenset[str]
    owner_scoped: bool
    operations: frozenset[StorageOperation]


_CONTRACTS = {
    StorageDomain.CONVERSATION: _DomainContract(
        "conversation_repository", frozenset({"postgres", "sqlite"}), True,
        frozenset({StorageOperation.READ, StorageOperation.WRITE, StorageOperation.DELETE}),
    ),
    StorageDomain.AUTHENTICATION: _DomainContract(
        "authentication_service", frozenset({"sqlite"}), False,
        frozenset({StorageOperation.READ}),
    ),
    StorageDomain.TASK_LIFECYCLE: _DomainContract(
        "task_runtime", frozenset({"sqlite"}), True,
        frozenset({StorageOperation.READ, StorageOperation.WRITE, StorageOperation.DELETE}),
    ),
    StorageDomain.OWNER_COORDINATION: _DomainContract(
        "owner_coordinator", frozenset({"postgres"}), True,
        frozenset({StorageOperation.READ, StorageOperation.WRITE, StorageOperation.COORDINATE}),
    ),
    StorageDomain.PERSONAL_MEMORY: _DomainContract(
        "owner_memory", frozenset({"encrypted_files"}), True,
        frozenset({StorageOperation.READ, StorageOperation.WRITE, StorageOperation.SEARCH, StorageOperation.DELETE}),
    ),
    StorageDomain.KNOWLEDGE: _DomainContract(
        "knowledge_core", frozenset({"sqlite"}), True,
        frozenset({StorageOperation.READ, StorageOperation.WRITE, StorageOperation.SEARCH, StorageOperation.DELETE}),
    ),
    StorageDomain.SPECIALIST_CONTROL: _DomainContract(
        "specialist_control_plane", frozenset({"sqlite"}), True,
        frozenset({StorageOperation.READ, StorageOperation.WRITE, StorageOperation.COORDINATE}),
    ),
    StorageDomain.DEVICE_INFERENCE: _DomainContract(
        "device_inference", frozenset({"device_local"}), True,
        frozenset({StorageOperation.EXECUTE, StorageOperation.READ, StorageOperation.WRITE}),
    ),
    StorageDomain.CACHE: _DomainContract(
        "derived_cache", frozenset({"local_files", "sqlite"}), False,
        frozenset({StorageOperation.READ, StorageOperation.WRITE, StorageOperation.CACHE, StorageOperation.DELETE}),
    ),
}


@dataclass(frozen=True)
class StorageRegistration:
    route_id: str
    domain: StorageDomain
    service: str
    backend: str
    locality: DataLocality
    repository: Any
    capabilities: frozenset[StorageOperation]
    approved: bool = False
    device_id: str | None = None
    healthy: bool = False


@dataclass(frozen=True)
class StorageRequest:
    domain: StorageDomain
    classification: DataClassification
    operation: StorageOperation
    owner_id: str | None = None
    target_device_id: str | None = None


@dataclass(frozen=True)
class ResolvedStorageRoute:
    route_id: str
    domain: StorageDomain
    service: str
    backend: str
    locality: DataLocality
    repository: Any
    owner_id: str | None
    device_id: str | None


class StorageRegistry:
    """Thread-safe registry of explicitly composed, service-owned repositories.

    A domain has one authoritative registration, except device inference where
    each approved device may register its own device-local repository.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._registrations: dict[str, StorageRegistration] = {}

    def register(self, registration: StorageRegistration) -> None:
        if not isinstance(registration, StorageRegistration):
            raise TypeError("registration must be a StorageRegistration")
        if not isinstance(registration.domain, StorageDomain):
            raise ValueError("unknown_storage_domain")
        if not isinstance(registration.locality, DataLocality):
            raise ValueError("unknown_storage_locality")
        if not isinstance(registration.capabilities, frozenset) or not registration.capabilities:
            raise ValueError("storage_capabilities_must_be_a_non_empty_frozenset")
        if any(not isinstance(item, StorageOperation) for item in registration.capabilities):
            raise ValueError("unknown_storage_capability")
        if not isinstance(registration.route_id, str) or not registration.route_id.strip() or len(registration.route_id) > 128:
            raise ValueError("invalid_storage_route_id")
        if registration.repository is None:
            raise ValueError("storage_repository_required")
        contract = _CONTRACTS[registration.domain]
        if registration.service != contract.service or registration.backend not in contract.backends:
            raise ValueError("storage_registration_violates_domain_contract")
        if not registration.capabilities.issubset(contract.operations):
            raise ValueError("storage_registration_exposes_unsupported_operation")
        if type(registration.approved) is not bool or type(registration.healthy) is not bool:
            raise ValueError("storage_approval_and_health_must_be_boolean")
        if registration.backend == "device_local" and registration.locality is not DataLocality.DEVICE:
            raise ValueError("device_local_backend_requires_device_locality")
        if registration.backend == "local_files" and registration.locality is not DataLocality.LOCAL:
            raise ValueError("local_files_backend_requires_local_locality")
        if registration.locality is DataLocality.DEVICE:
            if (not isinstance(registration.device_id, str) or not registration.device_id.strip()
                    or registration.device_id != registration.device_id.strip()
                    or len(registration.device_id) > 128):
                raise ValueError("device_local_storage_requires_canonical_device_id")
        elif registration.device_id is not None:
            raise ValueError("device_id_only_valid_for_device_local_storage")
        with self._lock:
            if registration.route_id in self._registrations:
                raise StorageRouteConflict("storage_route_id_already_registered")
            for existing in self._registrations.values():
                if existing.domain is registration.domain:
                    if registration.domain is not StorageDomain.DEVICE_INFERENCE:
                        raise StorageRouteConflict("authoritative_storage_domain_already_registered")
                    if existing.device_id == registration.device_id:
                        raise StorageRouteConflict("device_storage_already_registered")
            self._registrations[registration.route_id] = registration

    def set_health(self, route_id: str, healthy: bool) -> None:
        if type(healthy) is not bool:
            raise ValueError("health_state_must_be_boolean")
        with self._lock:
            current = self._registrations.get(route_id)
            if current is None:
                raise StorageRouteMissing("storage_route_not_registered")
            self._registrations[route_id] = StorageRegistration(
                **{**current.__dict__, "healthy": healthy}
            )

    def resolve(self, request: StorageRequest) -> ResolvedStorageRoute:
        if not isinstance(request, StorageRequest):
            raise TypeError("request must be a StorageRequest")
        if not isinstance(request.domain, StorageDomain):
            raise ValueError("unknown_storage_domain")
        if not isinstance(request.classification, DataClassification):
            raise ValueError("unknown_data_classification")
        if not isinstance(request.operation, StorageOperation):
            raise ValueError("unknown_storage_operation")
        contract = _CONTRACTS[request.domain]
        if contract.owner_scoped and (
            not isinstance(request.owner_id, str) or not request.owner_id.strip()
            or request.owner_id != request.owner_id.strip() or len(request.owner_id) > 200
        ):
            raise ValueError("owner_id_required_for_storage_domain")
        if not contract.owner_scoped and request.owner_id is not None:
            raise ValueError("owner_id_not_applicable_to_storage_domain")
        if request.operation not in contract.operations:
            raise StorageRouteUnavailable("operation_not_supported_for_storage_domain")

        with self._lock:
            candidates = [
                item for item in self._registrations.values()
                if item.domain is request.domain
            ]
        if request.classification is DataClassification.THIS_DEVICE_ONLY:
            if (not isinstance(request.target_device_id, str) or not request.target_device_id.strip()
                    or request.target_device_id != request.target_device_id.strip()):
                raise ValueError("this_device_only_requires_canonical_target_device")
            candidates = [
                item for item in candidates
                if item.locality is DataLocality.DEVICE and item.device_id == request.target_device_id
            ]
        else:
            if request.domain is StorageDomain.DEVICE_INFERENCE:
                if (not isinstance(request.target_device_id, str) or not request.target_device_id.strip()
                        or request.target_device_id != request.target_device_id.strip()):
                    raise ValueError("device_inference_requires_canonical_target_device")
                candidates = [item for item in candidates if item.device_id == request.target_device_id]
            elif request.target_device_id is not None:
                raise ValueError("target_device_only_valid_for_device_inference")

            if request.classification is DataClassification.LOCAL_ONLY:
                candidates = [item for item in candidates if item.locality in {DataLocality.LOCAL, DataLocality.DEVICE}]
            elif request.classification is DataClassification.CLOUD_ONLY:
                candidates = [item for item in candidates if item.locality is DataLocality.CLOUD]
            elif request.classification is DataClassification.ANY_APPROVED:
                candidates = [item for item in candidates if item.approved]

        if len(candidates) == 0:
            raise StorageRouteMissing("no_repository_matches_domain_and_privacy_policy")
        if len(candidates) != 1:
            raise StorageRouteConflict("ambiguous_authoritative_storage_route")
        selected = candidates[0]
        if not selected.approved:
            raise StorageRouteUnavailable("storage_route_not_approved")
        if not selected.healthy:
            raise StorageRouteUnavailable("storage_route_not_healthy")
        if request.operation not in selected.capabilities:
            raise StorageRouteUnavailable("storage_route_lacks_requested_capability")
        return ResolvedStorageRoute(
            route_id=selected.route_id,
            domain=selected.domain,
            service=selected.service,
            backend=selected.backend,
            locality=selected.locality,
            repository=selected.repository,
            owner_id=request.owner_id,
            device_id=selected.device_id,
        )


class StorageRouter:
    """Policy-only resolver; it never chooses a fallback repository."""

    def __init__(self, registry: StorageRegistry) -> None:
        if not isinstance(registry, StorageRegistry):
            raise TypeError("registry must be a StorageRegistry")
        self._registry = registry

    def route(self, request: StorageRequest) -> ResolvedStorageRoute:
        return self._registry.resolve(request)
