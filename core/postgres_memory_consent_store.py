"""PostgreSQL-backed owner memory-context consent.

Consent defaults to disabled. The service coordinates writes with the
PostgreSQL context gate through commit_memory_context_transition(), so consent
and gate reopening share one database transaction.
"""
from __future__ import annotations

from typing import Any


class PostgresMemoryConsentStore:
    """Consent-store adapter backed by the coordinator's durable PostgreSQL DB."""

    def __init__(self, coordinator: Any) -> None:
        if not callable(getattr(coordinator, "memory_context_enabled", None)):
            raise TypeError("coordinator must provide memory_context_enabled()")
        if not callable(getattr(coordinator, "set_memory_context_enabled", None)):
            raise TypeError("coordinator must provide set_memory_context_enabled()")
        self._coordinator = coordinator

    def is_enabled(self, owner_id: str) -> bool:
        return self._coordinator.memory_context_enabled(owner_id)

    def set_enabled(self, owner_id: str, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("memory_context_consent_must_be_boolean")
        self._coordinator.set_memory_context_enabled(owner_id, enabled)
