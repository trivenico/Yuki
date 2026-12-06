"""Explicit channel router for trusted notification delivery adapters."""
from __future__ import annotations

from typing import Any, Callable, Mapping


class NotificationDeliveryRouter:
    """Route only configured channels; never resolve handlers from message data."""

    _CHANNELS = frozenset({"email", "slack", "webhook"})

    def __init__(self, *, adapters: Mapping[str, Callable[[str, str, dict[str, Any], str], bool]]):
        if not isinstance(adapters, Mapping) or not adapters:
            raise ValueError("at least one trusted notification adapter is required")
        if any(channel not in self._CHANNELS or not callable(adapter)
               for channel, adapter in adapters.items()):
            raise ValueError("invalid trusted notification adapter mapping")
        self._adapters = dict(adapters)

    def __call__(self, destination_id: str, channel: str,
                 payload: dict[str, Any], idempotency_key: str) -> bool:
        adapter = self._adapters.get(channel)
        if adapter is None:
            return False
        try:
            result = adapter(destination_id, channel, payload, idempotency_key)
        except Exception:
            return False
        return result is True
