"""Trusted composition for workflow tasks sharing the built-in auth database.

Use this factory in the operator-owned worker supervisor factory. It deliberately
creates the workflow store against the auth service's exact SQLite database and
enables claim-time approval-session fencing; callers cannot silently opt out.
"""
from __future__ import annotations

from typing import Callable

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.auth import BuiltInAuthService


def build_authenticated_task_runtime(
    auth_service: BuiltInAuthService,
    *,
    authorize: Callable[[str, str, str], bool],
    artifact_store=None,
) -> TaskRuntime:
    """Build a TaskRuntime whose approval claims share auth's SQLite authority.

    The caller remains responsible for supplying a least-privilege task
    authorizer and for composing the worker supervisor around this runtime.
    """
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service must be a BuiltInAuthService.")
    if not callable(authorize):
        raise TypeError("authorize must be a callable task authorizer.")

    store = WorkflowRunStore(
        auth_service.database_path,
        require_active_approval_sessions=True,
    )
    try:
        return TaskRuntime(store, authorize=authorize, artifact_store=artifact_store)
    except BaseException:
        close = getattr(store, "close", None)
        if callable(close):
            close()
        raise
