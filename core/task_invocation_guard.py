"""Live TaskRuntime lease fence for task-scoped tool invocations.

The guard is host-owned and must be constructed from the exact successful claim.
It is an additional execution fence, not a replacement for tool authorization.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from automation.task_runtime import TaskRuntime


class TaskInvocationGuard:
    """Fail-closed callable that verifies the exact worker claim before each side effect."""

    def __init__(
        self,
        runtime: TaskRuntime,
        *,
        service_actor_id: str,
        task_id: str,
        worker_id: str,
        expected_attempts: int,
        cancellation_requested: Callable[[], bool] | None = None,
    ) -> None:
        if not isinstance(runtime, TaskRuntime):
            raise TypeError("runtime must be a TaskRuntime.")
        for value, field in (
            (service_actor_id, "service_actor_id"),
            (task_id, "task_id"),
            (worker_id, "worker_id"),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{field} must be bounded non-empty text.")
        if type(expected_attempts) is not int or expected_attempts < 1:
            raise ValueError("expected_attempts must be a positive integer.")
        if cancellation_requested is not None and not callable(cancellation_requested):
            raise TypeError("cancellation_requested must be callable.")
        self._runtime = runtime
        self._actor = service_actor_id.strip()
        self.task_id = task_id.strip()
        self.worker_id = worker_id.strip()
        self.expected_attempts = expected_attempts
        self._cancelled = (
            (lambda: False) if cancellation_requested is None else cancellation_requested
        )

    def __call__(self) -> bool:
        """Return literal True only while the original claim is live and uncancelled."""
        try:
            # Only an explicit literal False proves cancellation is absent.
            # None, truthy/falsy lookalikes, and callback failures fail closed.
            if self._cancelled() is not False:
                return False
            record = self._runtime.get(actor_id=self._actor, task_id=self.task_id)
            if (
                record.task_id != self.task_id
                or record.state != "running"
                or record.lease_owner != self.worker_id
                or record.attempts != self.expected_attempts
                or not isinstance(record.lease_expires_at, str)
            ):
                return False
            expires = datetime.fromisoformat(record.lease_expires_at)
            if expires.tzinfo is None:
                return False
            return expires > datetime.now(timezone.utc)
        except Exception:
            return False


class TaskInvocationPolicy:
    """Combine a live task fence with an existing trusted tool policy."""

    def __init__(self, invocation_guard: TaskInvocationGuard, trusted_policy) -> None:
        if not callable(invocation_guard):
            raise TypeError("invocation_guard must be callable.")
        if not callable(getattr(trusted_policy, "authorize_tool", None)):
            raise TypeError("trusted_policy must provide authorize_tool(name).")
        self._guard = invocation_guard
        self._trusted_policy = trusted_policy

    def authorize_tool(self, name: str) -> bool:
        try:
            if self._guard() is not True:
                return False
            return self._trusted_policy.authorize_tool(name) is True
        except Exception:
            return False
