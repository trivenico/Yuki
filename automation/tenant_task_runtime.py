"""TaskRuntime-compatible facade bound to one tenant-owned worker task.

The facade binds one trusted owner context, task ID, and optional worker ID.
It re-reads authoritative tenant storage for lease checks and routes lifecycle
writes through tenant-scoped SQL operations only.
"""
from __future__ import annotations

from typing import Callable

from automation.task_ownership import TaskOwnerContext
from automation.task_runtime import TaskRecord, TaskRuntime
from automation.tenant_workflow_store import TenantWorkflowRunStore


class TenantTaskRuntime(TaskRuntime):
    """Per-task TaskRuntime read view backed by tenant-scoped storage."""

    def __init__(
        self,
        store: TenantWorkflowRunStore,
        *,
        owner: TaskOwnerContext,
        task_id: str,
        authorize: Callable[[str, str, str], bool],
        worker_id: str | None = None,
    ) -> None:
        if not isinstance(store, TenantWorkflowRunStore):
            raise TypeError("store must be a TenantWorkflowRunStore.")
        if type(owner) is not TaskOwnerContext:
            raise TypeError("trusted TaskOwnerContext is required.")
        if (
            not isinstance(task_id, str) or not task_id.strip()
            or len(task_id) > 200 or "\x00" in task_id
        ):
            raise ValueError("task_id must be bounded non-empty text.")
        if not callable(authorize):
            raise TypeError("authorize must be callable.")
        # Deliberately do not call TaskRuntime.__init__: its store contract is
        # the legacy WorkflowRunStore. This adapter implements the TaskRuntime
        # task lifecycle methods explicitly against tenant-scoped operations.
        self.store = store
        self.authorize = authorize
        if worker_id is not None and (
            not isinstance(worker_id, str) or not worker_id.strip()
            or len(worker_id) > 200 or "\x00" in worker_id
        ):
            raise ValueError("worker_id must be bounded non-empty text when provided.")
        self._owner = owner
        self._task_id = task_id.strip()
        self._worker_id = worker_id.strip() if worker_id is not None else None

    @property
    def owner_context(self) -> TaskOwnerContext:
        """Return the immutable host-resolved owner bound to this runtime."""
        return self._owner

    @property
    def bound_task_id(self) -> str:
        """Return the single task identity this runtime is permitted to access."""
        return self._task_id

    @property
    def bound_worker_id(self) -> str | None:
        """Return the worker identity bound at construction, if any."""
        return self._worker_id

    def get(self, *, actor_id: str, task_id: str) -> TaskRecord:
        actor = self._actor(actor_id)
        if task_id != self._task_id:
            raise KeyError("task not found.")
        if not self._allowed(actor, "task:read", task_id):
            raise PermissionError("task read is not authorized.")
        owned = self.store.get(owner=self._owner, run_id=task_id)
        if owned is None:
            raise KeyError("task not found.")
        return self._record(owned.run)

    def _authorize_task(self, actor_id: str, action: str) -> str:
        actor = self._actor(actor_id)
        if not self._allowed(actor, action, self._task_id):
            raise PermissionError(f"{action} is not authorized.")
        return actor

    def _require_worker(self) -> str:
        if self._worker_id is None:
            raise PermissionError("this task runtime is not bound to a worker identity.")
        return self._worker_id

    def complete(
        self, *, actor_id: str, task_id: str, expected_version: int,
        worker_id: str, result: dict | list,
    ) -> TaskRecord:
        self._authorize_task(actor_id, "task:complete")
        worker = self._require_worker()
        if task_id != self._task_id or worker_id != worker:
            raise PermissionError("task or worker binding mismatch.")
        finished = self.store.finish(
            owner=self._owner, run_id=self._task_id, worker_id=worker,
            expected_version=expected_version, state="succeeded",
            actor_id=worker, result=result,
        )
        return self._record(finished.run)

    def fail(
        self, *, actor_id: str, task_id: str, expected_version: int,
        worker_id: str, error_code: str,
    ) -> TaskRecord:
        self._authorize_task(actor_id, "task:fail")
        worker = self._require_worker()
        if task_id != self._task_id or worker_id != worker:
            raise PermissionError("task or worker binding mismatch.")
        failed = self.store.finish(
            owner=self._owner, run_id=self._task_id, worker_id=worker,
            expected_version=expected_version, state="failed",
            actor_id=worker, error_code=error_code,
        )
        return self._record(failed.run)

    def record_progress(
        self, *, actor_id: str, task_id: str, expected_version: int,
        message: str, percent: int | None = None,
    ) -> TaskRecord:
        self._authorize_task(actor_id, "task:progress")
        worker = self._require_worker()
        if task_id != self._task_id:
            raise KeyError("task not found.")
        if not isinstance(message, str) or not message.strip() or len(message) > 1000 or "\x00" in message:
            raise ValueError("message must be non-empty bounded text.")
        if percent is not None and (type(percent) is not int or not 0 <= percent <= 100):
            raise ValueError("percent must be an integer from 0 to 100.")
        payload = {"message": message.strip(), "percent": percent}
        self.store.append_event(
            owner=self._owner, run_id=self._task_id, kind="task.progress",
            actor_id=worker, worker_id=worker, payload=payload,
            expected_version=expected_version,
        )
        return self.get(actor_id=actor_id, task_id=task_id)

    def record_artifact(
        self, *, actor_id: str, task_id: str, expected_version: int,
        artifact_type: str, reference: str, metadata: dict | None = None,
    ) -> TaskRecord:
        self._authorize_task(actor_id, "task:artifact")
        worker = self._require_worker()
        if task_id != self._task_id:
            raise KeyError("task not found.")
        import re
        if not isinstance(artifact_type, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", artifact_type):
            raise ValueError("artifact_type must be a bounded identifier.")
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 2000 or "\x00" in reference:
            raise ValueError("reference must be non-empty bounded text.")
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be an object.")
        payload = {
            "artifact_type": artifact_type, "reference": reference.strip(),
            "metadata": metadata,
        }
        self.store.append_event(
            owner=self._owner, run_id=self._task_id, kind="task.artifact",
            actor_id=worker, worker_id=worker, payload=payload,
            expected_version=expected_version,
        )
        return self.get(actor_id=actor_id, task_id=task_id)

    def renew_lease(
        self, *, actor_id: str, task_id: str, worker_id: str,
        expected_version: int, lease_seconds: int = 60,
    ) -> TaskRecord:
        self._authorize_task(actor_id, "task:lease:renew")
        worker = self._require_worker()
        if task_id != self._task_id or worker_id != worker:
            raise PermissionError("task or worker binding mismatch.")
        renewed = self.store.renew_lease(
            owner=self._owner, run_id=self._task_id, worker_id=worker,
            expected_version=expected_version, lease_seconds=lease_seconds,
        )
        return self._record(renewed.run)
