"""Authenticated application boundary for resolving interrupted task-plan steps.

The service deliberately delegates authorization and external outcome checks to
application-owned callbacks. TaskStore then enforces lease, plan, checkpoint,
and audit invariants atomically.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from yuki_agent_runtime import TaskStore


class TaskPlanRecoveryService:
    """Resolve pending steps only after authorization and outcome verification."""

    def __init__(
        self,
        *,
        task_store: TaskStore,
        authorize: Callable[..., bool],
        verify_outcome: Callable[..., Mapping[str, Any]],
    ) -> None:
        if not isinstance(task_store, TaskStore):
            raise TypeError("task_store must be a TaskStore")
        if not callable(authorize) or not callable(verify_outcome):
            raise TypeError("authorization and outcome verifier callbacks are required")
        self._store = task_store
        self._authorize = authorize
        self._verify_outcome = verify_outcome

    def resolve(
        self,
        task_id: str,
        worker_id: str,
        plan: Mapping[str, Any],
        step_id: str,
        *,
        expected_version: int,
        resolution: str,
        resolution_reference: str,
    ) -> dict[str, Any]:
        """Authorize, verify, then atomically resolve the exact pending step."""
        if not isinstance(resolution, str) or resolution not in {"confirmed_completed", "confirmed_not_executed"}:
            raise ValueError("recovery resolution is invalid")
        authorized = self._authorize(
            task_id=task_id,
            worker_id=worker_id,
            step_id=step_id,
            resolution=resolution,
            resolution_reference=resolution_reference,
        )
        if authorized is not True:
            raise PermissionError("task-plan recovery is not authorized")
        verification = self._verify_outcome(
            task_id=task_id,
            step_id=step_id,
            resolution=resolution,
            resolution_reference=resolution_reference,
        )
        if not isinstance(verification, Mapping) or verification.get("verified") is not True:
            raise ValueError("external task-step outcome was not verified")
        if verification.get("resolution") != resolution:
            raise ValueError("verified outcome does not match requested recovery resolution")
        if set(verification) - {"verified", "resolution", "step_result"}:
            raise ValueError("outcome verifier returned unsupported fields")
        step_result = verification.get("step_result")
        if resolution == "confirmed_completed" and not isinstance(step_result, dict):
            raise ValueError("verified completion must include a result object")
        if resolution == "confirmed_not_executed" and step_result is not None:
            raise ValueError("not-executed verification cannot include a step result")
        return self._store.resolve_task_plan_step_recovery(
            task_id,
            worker_id,
            dict(plan),
            step_id,
            expected_version=expected_version,
            resolution=resolution,
            resolution_reference=resolution_reference,
            step_result=step_result,
        )
