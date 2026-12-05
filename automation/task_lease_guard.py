"""Fail-closed worker lease watchdog for gate-first sandbox monitoring."""
from __future__ import annotations

from datetime import datetime, timezone

from automation.task_runtime import TaskRuntime


class TaskLeaseGuard:
    """Check cancellation/lease ownership and renew a worker lease when needed.

    Pass one instance as GateFirstDockerSandboxExecutor's cancellation_check.
    Every poll re-reads authoritative task state; authorization, lease races,
    malformed timestamps, and storage failures all stop execution.
    """

    def __init__(
        self,
        runtime: TaskRuntime,
        *,
        actor_id: str,
        task_id: str,
        worker_id: str,
        expected_owner_id: str,
        lease_seconds: int = 60,
        renew_before_seconds: int = 20,
    ) -> None:
        if not isinstance(runtime, TaskRuntime):
            raise TypeError("runtime must be a TaskRuntime")
        for value, field in (
            (actor_id, "actor_id"),
            (task_id, "task_id"),
            (worker_id, "worker_id"),
            (expected_owner_id, "expected_owner_id"),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{field} must be non-empty bounded text")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        if type(renew_before_seconds) is not int or not 0 <= renew_before_seconds < lease_seconds:
            raise ValueError("renew_before_seconds must be non-negative and less than lease_seconds")
        self.runtime = runtime
        self.actor_id = actor_id.strip()
        self.task_id = task_id.strip()
        self.worker_id = worker_id.strip()
        self.expected_owner_id = expected_owner_id.strip()
        self.lease_seconds = lease_seconds
        self.renew_before_seconds = renew_before_seconds

    def __call__(self) -> bool:
        """Return True when execution must stop; never mask an authorization failure."""
        try:
            task = self.runtime.get(actor_id=self.actor_id, task_id=self.task_id)
            if (
                task.owner_id != self.expected_owner_id
                or task.state != "running"
                or task.lease_owner != self.worker_id
            ):
                return True
            expiry = datetime.fromisoformat(task.lease_expires_at)
            if expiry.tzinfo is None:
                return True
            remaining = (expiry.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                return True
            if remaining <= self.renew_before_seconds:
                self.runtime.renew_lease(
                    actor_id=self.actor_id,
                    task_id=self.task_id,
                    worker_id=self.worker_id,
                    expected_version=task.version,
                    lease_seconds=self.lease_seconds,
                )
            return False
        except Exception:
            return True
