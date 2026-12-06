"""Least-privilege authorization for the gate-first execution worker.

This policy is intentionally separate from the ordinary provider-backed
specialist worker. It can claim only registry-validated executable tasks and
can read, renew, complete, fail, or journal artifacts only while a task is
running and carries durable owner/spec identity.
"""
from __future__ import annotations

from datetime import datetime, timezone

from automation.workflow_store import WorkflowRunStore


class GateFirstWorkerAuthorizer:
    """Callable TaskRuntime policy for one internal gate-first worker identity."""

    _TASK_ACTIONS = frozenset({
        "task:read",
        "task:lease:renew",
        "task:complete",
        "task:fail",
        "task:artifact",
        "task:sandbox:event",
        "task:evidence:attach",
    })

    def __init__(self, store: WorkflowRunStore, *, service_actor_id: str) -> None:
        if not isinstance(store, WorkflowRunStore):
            raise TypeError("store must be a WorkflowRunStore")
        if (
            not isinstance(service_actor_id, str)
            or not service_actor_id.strip()
            or len(service_actor_id) > 200
            or "\x00" in service_actor_id
        ):
            raise ValueError("service_actor_id must be bounded non-empty text")
        self.store = store
        self.service_actor_id = service_actor_id.strip()

    def __call__(self, actor_id: str, action: str, task_id: str) -> bool:
        """Return False on unknown actions, missing tasks, or incomplete identity."""
        if actor_id != self.service_actor_id:
            return False
        if action == "task:claim":
            return task_id == ""
        if action not in self._TASK_ACTIONS:
            return False
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200 or "\x00" in task_id:
            return False
        try:
            task = self.store.get(task_id)
        except Exception:
            return False
        if task is None:
            return False
        if not task.owner_id or not task.agent_execution_spec_id or not task.agent_execution_spec_sha256:
            return False
        if action in {"task:evidence:attach", "task:read"} and task.state == "succeeded":
            return True
        if task.state != "running" or task.lease_owner != self.service_actor_id:
            return False
        try:
            lease_expiry = datetime.fromisoformat(task.lease_expires_at)
            if lease_expiry.tzinfo is None or lease_expiry <= datetime.now(timezone.utc):
                return False
        except (TypeError, ValueError):
            return False
        return True
