"""Desktop shutdown adapter over the shared resource lifecycle."""
from __future__ import annotations

from typing import Any, Callable, Iterable

from core.resource_lifecycle import ResourceLifecycle, ResourceShutdownError


class DesktopShutdownError(RuntimeError):
    """Raised after desktop shutdown prerequisites or resources fail."""


class DesktopServiceLifecycle:
    """Close unique desktop resources in reverse order; retain failed hooks."""

    def __init__(self, resources: Iterable[Any]) -> None:
        self._lifecycle = ResourceLifecycle(resources)

    @property
    def closed(self) -> bool:
        return self._lifecycle.closed

    def close(self, *, before_close: Callable[[], Any] | None = None) -> None:
        try:
            self._lifecycle.close(before_close=before_close)
        except ResourceShutdownError as exc:
            raise DesktopShutdownError(str(exc)) from exc
