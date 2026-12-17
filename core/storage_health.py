"""Explicit fail-closed health checks for registered storage routes.

No probes run in the background. Trusted composition supplies each probe and
invokes check() from its lifecycle/monitoring integration.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Callable

from core.storage_routing import StorageRegistry


@dataclass(frozen=True)
class StorageHealthResult:
    route_id: str
    healthy: bool
    reason: str


class StorageHealthController:
    """Run trusted probes and update health without changing approval."""

    def __init__(self, registry: StorageRegistry) -> None:
        if not isinstance(registry, StorageRegistry):
            raise TypeError("registry must be a StorageRegistry")
        self._registry = registry
        self._lock = RLock()
        self._probes: dict[str, Callable[[], bool]] = {}
        self._results: dict[str, StorageHealthResult] = {}

    def register_probe(self, route_id: str, probe: Callable[[], bool]) -> None:
        if not isinstance(route_id, str) or not route_id.strip() or route_id != route_id.strip() or len(route_id) > 128:
            raise ValueError("invalid_storage_route_id")
        if not callable(probe):
            raise TypeError("storage_health_probe_must_be_callable")
        with self._lock:
            if route_id in self._probes:
                raise ValueError("storage_health_probe_already_registered")
            self._registry.set_health(route_id, False)
            self._probes[route_id] = probe
            self._results[route_id] = StorageHealthResult(
                route_id=route_id, healthy=False, reason="not_checked",
            )

    def check(self, route_id: str) -> StorageHealthResult:
        # Serialize completion with withdrawal so a stale successful probe
        # cannot restore health after a resource has been revoked.
        with self._lock:
            probe = self._probes.get(route_id)
            if probe is None:
                raise KeyError("storage_health_probe_not_registered")
            try:
                outcome = probe()
                healthy = outcome if type(outcome) is bool else False
                reason = "probe_ok" if healthy else (
                    "probe_returned_false" if type(outcome) is bool else "probe_result_not_boolean"
                )
            except Exception:
                healthy = False
                reason = "probe_failed"
            self._registry.set_health(route_id, healthy)
            result = StorageHealthResult(route_id=route_id, healthy=healthy, reason=reason)
            self._results[route_id] = result
            return result

    def withdraw(self, route_id: str) -> None:
        """Fail closed before a resource is revoked or closed."""
        with self._lock:
            if route_id not in self._probes:
                raise KeyError("storage_health_probe_not_registered")
            self._registry.set_health(route_id, False)
            del self._probes[route_id]
            self._results[route_id] = StorageHealthResult(
                route_id=route_id, healthy=False, reason="withdrawn",
            )

    def snapshot(self) -> tuple[StorageHealthResult, ...]:
        """Return the latest immutable health result for every registered route."""
        with self._lock:
            return tuple(self._results[key] for key in sorted(self._results))


def sqlite_auth_service_probe(auth_service: object) -> Callable[[], bool]:
    """Build a read-only SELECT 1 probe for the concrete authentication service."""
    from core.auth import BuiltInAuthService

    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("probe_requires_builtin_auth_service")

    def probe() -> bool:
        with auth_service._connect() as connection:
            row = connection.execute("SELECT 1").fetchone()
            return row is not None and row[0] == 1

    return probe


def sqlite_conversation_store_probe(store: object) -> Callable[[], bool]:
    """Build a read-only SELECT 1 probe for a concrete ConversationStore."""
    from core.conversation_store import ConversationStore

    if type(store) is not ConversationStore:
        raise TypeError("probe_requires_concrete_sqlite_conversation_store")

    def probe() -> bool:
        with store._connect() as connection:
            row = connection.execute("SELECT 1").fetchone()
            return row is not None and row[0] == 1

    return probe


def sqlite_workflow_store_probe(store: object) -> Callable[[], bool]:
    """Build a read-only SELECT 1 probe for a concrete WorkflowRunStore."""
    from automation.workflow_store import WorkflowRunStore

    if type(store) is not WorkflowRunStore:
        raise TypeError("probe_requires_concrete_sqlite_workflow_store")

    def probe() -> bool:
        with store._connect() as connection:
            row = connection.execute("SELECT 1").fetchone()
            return row is not None and row[0] == 1

    return probe


def postgres_owner_coordinator_probe(coordinator: object) -> Callable[[], bool]:
    """Build a bounded SELECT 1 probe for the trusted PostgreSQL coordinator.

    The coordinator owns its pool and configures a finite pool acquisition
    timeout. The probe uses that pool through a short-lived connection and
    does not expose it to the router or application callers.
    """
    from core.postgres_owner_operation_coordinator import PostgresOwnerOperationCoordinator

    if not isinstance(coordinator, PostgresOwnerOperationCoordinator):
        raise TypeError("probe_requires_postgres_owner_operation_coordinator")
    pool = getattr(coordinator, "_pool", None)
    if pool is None or not callable(getattr(pool, "connection", None)):
        raise TypeError("postgres_owner_coordinator_pool_unavailable")

    def probe() -> bool:
        with pool.connection() as connection:
            row = connection.execute("SELECT 1").fetchone()
            if isinstance(row, dict):
                return row.get("?column?") == 1 or next(iter(row.values()), None) == 1
            return row is not None and row[0] == 1

    return probe


def sqlite_specialist_coordinator_probe(coordinator: object) -> Callable[[], bool]:
    """Build a read-only SELECT 1 probe for the specialist control-plane DB."""
    from automation.agent_coordinator import SpecialistAgentCoordinator

    if not isinstance(coordinator, SpecialistAgentCoordinator):
        raise TypeError("probe_requires_specialist_agent_coordinator")

    def probe() -> bool:
        with coordinator._connect() as connection:
            row = connection.execute("SELECT 1").fetchone()
            return row is not None and row[0] == 1

    return probe


def postgres_conversation_store_probe(store: object) -> Callable[[], bool]:
    """Build a bounded read-only SELECT 1 probe for PostgreSQL conversations."""
    from core.postgres_conversation_store import PostgresConversationStore

    if type(store) is not PostgresConversationStore:
        raise TypeError("probe_requires_concrete_postgres_conversation_store")
    pool = getattr(store, "pool", None)
    if pool is None or not callable(getattr(pool, "connection", None)):
        raise TypeError("postgres_conversation_store_pool_unavailable")

    def probe() -> bool:
        with pool.connection() as connection:
            row = connection.execute("SELECT 1").fetchone()
            if isinstance(row, dict):
                return row.get("?column?") == 1 or next(iter(row.values()), None) == 1
            return row is not None and row[0] == 1

    return probe
