"""Trusted health composition for the configured conversation repository."""
from __future__ import annotations

from typing import Any

from core.storage_health import (
    StorageHealthController,
    postgres_conversation_store_probe,
    sqlite_conversation_store_probe,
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
    store: Any, *, interval_seconds: float = 30.0,
) -> StorageHealthSupervisor:
    """Compose a read-only health monitor around the application's real store.

    The registration is deliberately not approved for storage-router traffic.
    This monitor observes the repository already owned by ConversationApplicationRuntime;
    it does not redirect requests or grant a new data-access capability.
    """
    from core.conversation_store import ConversationStore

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
    controller = StorageHealthController(registry)
    return StorageHealthSupervisor(
        controller,
        {"conversation-primary-health": probe},
        interval_seconds=interval_seconds,
    )
