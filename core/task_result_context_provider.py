"""Authenticated, opt-in task-result context retrieval.

The caller must explicitly select a task and supply the authenticated owner and
conversation session. Only completed results are exposed, and the rendered
payload remains untrusted reference data.
"""
from __future__ import annotations

from typing import Any

from core.task_result_context import build_task_result_context


class TaskResultContextProvider:
    """Resolve one completed task result through TaskStore's owner boundary."""

    def __init__(self, task_store: Any):
        getter = getattr(task_store, "get_for_owner", None)
        if not callable(getter):
            raise TypeError("task_store must provide get_for_owner()")
        self._task_store = task_store

    def get_context(
        self,
        task_id: str,
        *,
        owner_id: str,
        session_id: str,
        max_chars: int = 6_000,
    ) -> str | None:
        """Return context only for the exact authenticated owner/session.

        No task discovery, cross-session lookup, or automatic conversation
        injection is performed by this provider.
        """
        task = self._task_store.get_for_owner(
            task_id, owner_id=owner_id, session_id=session_id,
        )
        if task is None or task.get("status") != "completed":
            return None
        if "result" not in task or task["result"] is None:
            return None
        return build_task_result_context(
            task_id, {"task_result": task["result"]}, max_chars=max_chars,
        )


__all__ = ["TaskResultContextProvider"]
