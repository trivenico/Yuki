"""Trusted health composition for required strict-API repositories."""
from __future__ import annotations

from typing import Any

from core.storage_health import (
    StorageHealthController,
    postgres_conversation_store_probe,
    sqlite_conversation_store_probe,
    sqlite_auth_service_probe,
)
from core.storage_health_supervisor import StorageHealthSupervisor
from core.storage_routing import (
    DataLocality,
    StorageDomain,
    StorageOperation,
    StorageRegistration,
    StorageRegistry,
)


def build_conversation_storage_health_supervisor(
    store: Any, auth_service: Any, *, interval_seconds: float = 30.0,
) -> StorageHealthSupervisor:
    """Compose a read-only health monitor around the application's real store.

    The registration is deliberately not approved for storage-router traffic.
    This monitor observes the repository already owned by ConversationApplicationRuntime;
    it does not redirect requests or grant a new data-access capability.
    """
    from core.conversation_store import ConversationStore
    from core.auth import BuiltInAuthService

    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("unsupported_auth_service_for_health_monitor")

    if type(store) is ConversationStore:
        backend = "sqlite"
        locality = DataLocality.LOCAL
        probe = sqlite_conversation_store_probe(store)
    elif (
        type(store).__module__ == "core.postgres_conversation_store"
        and type(store).__name__ == "PostgresConversationStore"
    ):
        # Import only when the configured concrete backend is PostgreSQL.
        from core.postgres_conversation_store import PostgresConversationStore
        if type(store) is not PostgresConversationStore:
            raise TypeError("unsupported_conversation_store_for_health_monitor")
        backend = "postgres"
        locality = DataLocality.CLOUD
        probe = postgres_conversation_store_probe(store)
    else:
        raise TypeError("unsupported_conversation_store_for_health_monitor")

    registry = StorageRegistry()
    registry.register(StorageRegistration(
        route_id="conversation-primary-health",
        domain=StorageDomain.CONVERSATION,
        service="conversation_repository",
        backend=backend,
        locality=locality,
        repository=store,
        capabilities=frozenset({StorageOperation.READ}),
        approved=False,
        healthy=False,
    ))
    auth_probe = sqlite_auth_service_probe(auth_service)
    registry.register(StorageRegistration(
        route_id="authentication-primary-health",
        domain=StorageDomain.AUTHENTICATION,
        service="authentication_service",
        backend="sqlite",
        locality=DataLocality.LOCAL,
        repository=auth_service,
        capabilities=frozenset({StorageOperation.READ}),
        approved=False,
        healthy=False,
    ))
    controller = StorageHealthController(registry)
    return StorageHealthSupervisor(
        controller,
        {
            "conversation-primary-health": probe,
            "authentication-primary-health": auth_probe,
        },
        interval_seconds=interval_seconds,
    )
