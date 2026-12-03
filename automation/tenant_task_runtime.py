"""TaskRuntime-compatible read view for one tenant-owned worker task.

The view is intentionally bound to one trusted owner context and one task ID.
It exists so the existing TaskInvocationGuard can re-read the authoritative
tenant-scoped lease before each local or remote tool side effect.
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
        # the legacy WorkflowRunStore. This subclass implements only the
        # TaskRuntime.get surface required by TaskInvocationGuard.
        self.store = store
        self.authorize = authorize
        self._owner = owner
        self._task_id = task_id.strip()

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
