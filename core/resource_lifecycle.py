"""Shared retryable ownership for application resources.

Resources are closed in reverse construction order. Successful closes are
remembered, failed closes retain their handles for a later retry, and optional
shutdown prerequisites run before any owned resource is released.
"""
from __future__ import annotations

from threading import RLock
from typing import Any, Callable, Iterable


class ResourceShutdownError(RuntimeError):
    """Raised when a shutdown prerequisite or one or more resources fail."""


class ResourceLifecycle:
    """Own closeable resources with deterministic, retryable teardown."""

    def __init__(self, resources: Iterable[Any], *, stop_on_error: bool = False) -> None:
        if type(stop_on_error) is not bool:
            raise TypeError("stop_on_error must be a boolean.")
        self._resources = tuple(resources)
        self._stop_on_error = stop_on_error
        self._closed_resources: set[int] = set()
        self._before_close_complete = False
        self._closed = False
        self._lock = RLock()

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def close(self, *, before_close: Callable[[], Any] | None = None) -> None:
        with self._lock:
            if self._closed:
                return
            if not self._before_close_complete:
                if before_close is None:
                    self._before_close_complete = True
                else:
                    try:
                        before_close()
                        self._before_close_complete = True
                    except Exception as exc:
                        raise ResourceShutdownError(
                            "Shutdown prerequisite failed; owned resources remain open for retry."
                        ) from exc

            errors: list[Exception] = []
            seen: set[int] = set()
            for resource in reversed(self._resources):
                if resource is None or id(resource) in seen:
                    continue
                seen.add(id(resource))
                if id(resource) in self._closed_resources:
                    continue
                close = getattr(resource, "close", None)
                if not callable(close):
                    self._closed_resources.add(id(resource))
                    continue
                try:
                    close()
                    self._closed_resources.add(id(resource))
                except Exception as exc:
                    errors.append(exc)
                    # Some resources borrow earlier resources in construction
                    # order. In that mode, never release dependencies after a
                    # borrower fails to close; retain them for a later retry.
                    if self._stop_on_error:
                        break

            expected = {id(resource) for resource in self._resources if resource is not None}
            self._closed = self._before_close_complete and expected.issubset(
                self._closed_resources
            )
            if errors:
                raise ResourceShutdownError(
                    f"{len(errors)} resource shutdown operation(s) failed; "
                    "successful cleanup is retained and failed resources can be retried."
                ) from errors[0]
def rollback_resources(
    original_error: BaseException,
    resources: Iterable[Any],
    *,
    stop_on_error: bool = False,
) -> ResourceLifecycle:
    """Close partially constructed resources without losing failed handles.

    A failed startup must preserve its original exception. If cleanup itself
    fails, attach the retryable lifecycle to that exception so the caller or
    supervisor can retry teardown instead of silently leaking the resource.
    Resources are supplied in construction order and closed in reverse order.
    """
    lifecycle = ResourceLifecycle(resources, stop_on_error=stop_on_error)
    try:
        lifecycle.close()
    except Exception as cleanup_error:
        try:
            setattr(original_error, "yuki_cleanup_lifecycle", lifecycle)
        except Exception:
            pass
        add_note = getattr(original_error, "add_note", None)
        if callable(add_note):
            add_note(
                "Yuki startup rollback was incomplete; retry cleanup through "
                "exception.yuki_cleanup_lifecycle.close(). "
                f"Cleanup error: {type(cleanup_error).__name__}."
            )
    return lifecycle
