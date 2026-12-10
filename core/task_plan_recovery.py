"""Authenticated application boundary for resolving interrupted task-plan steps.

The service deliberately delegates authorization and external outcome checks to
application-owned callbacks. TaskStore then enforces lease, plan, checkpoint,
and audit invariants atomically.
"""
from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Mapping
from typing import Any

from core.task_plan import validate_task_plan
from core.task_plan_results import build_step_result_record
from yuki_agent_runtime import TaskStore


class TaskPlanRecoveryService:
    """Resolve pending steps only after authorization and outcome verification."""

    def __init__(
        self,
        *,
        task_store: TaskStore,
        authorize: Callable[..., bool],
        verify_outcome: Callable[..., Mapping[str, Any]],
        available: bool = True,
    ) -> None:
        if not isinstance(task_store, TaskStore):
            raise TypeError("task_store must be a TaskStore")
        if not callable(authorize) or not callable(verify_outcome):
            raise TypeError("authorization and outcome verifier callbacks are required")
        if type(available) is not bool:
            raise TypeError("available must be a boolean")
        self._store = task_store
        self._authorize = authorize
        self._verify_outcome = verify_outcome
        self._available = available
        self._lifecycle_lock = threading.RLock()

    def set_available(self, available: bool) -> None:
        """Fence recovery operations while the owning host is starting or closing."""
        if type(available) is not bool:
            raise TypeError("available must be a boolean")
        with self._lifecycle_lock:
            self._available = available

    def resolve(
        self,
        task_id: str,
        worker_id: str,
        plan: Mapping[str, Any],
        step_id: str,
        *,
        actor_id: str,
        expected_version: int,
        resolution: str,
        resolution_reference: str,
    ) -> dict[str, Any]:
        """Serialize recovery with host lifecycle changes."""
        with self._lifecycle_lock:
            if not self._available:
                raise RuntimeError("task-plan recovery service is unavailable")
            return self._resolve_available(
                task_id, worker_id, plan, step_id,
                actor_id=actor_id,
                expected_version=expected_version,
                resolution=resolution,
                resolution_reference=resolution_reference,
            )

    def _resolve_available(
        self,
        task_id: str,
        worker_id: str,
        plan: Mapping[str, Any],
        step_id: str,
        *,
        actor_id: str,
        expected_version: int,
        resolution: str,
        resolution_reference: str,
    ) -> dict[str, Any]:
        """Authorize, verify, then atomically resolve the exact pending step."""
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 128:
            raise ValueError("actor_id must be bounded authenticated identity text")
        if not isinstance(resolution, str) or resolution not in {"confirmed_completed", "confirmed_not_executed"}:
            raise ValueError("recovery resolution is invalid")
        if (not isinstance(resolution_reference, str) or not resolution_reference.strip()
                or len(resolution_reference) > 160
                or any(ord(char) < 32 for char in resolution_reference)):
            raise ValueError("resolution_reference must be bounded non-empty text")
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
            raise ValueError("expected_version must be a positive integer")
        checkpoint_record = self._store.get_checkpoint(task_id, worker_id)
        if checkpoint_record is None or checkpoint_record["version"] != expected_version:
            raise ValueError("checkpoint version conflict")
        checkpoint = checkpoint_record["checkpoint"]
        if checkpoint["pending_step_id"] != step_id:
            raise ValueError("recovery step does not match the durable pending step")
        canonical_plan = validate_task_plan(plan)
        plan_digest = hashlib.sha256(
            json.dumps(canonical_plan, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        stored_plan_digest = checkpoint["working_state"].get("task_plan_digest")
        if not isinstance(stored_plan_digest, str) or stored_plan_digest != plan_digest:
            raise ValueError("task plan identity mismatch during recovery")
        authorized = self._authorize(
            actor_id=actor_id,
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
        if resolution == "confirmed_completed":
            step_result = build_step_result_record(
                task_id=task_id,
                step_id=step_id,
                plan_digest=plan_digest,
                result=step_result,
                origin="operator_recovery",
                actor_id=actor_id,
                resolution_reference=resolution_reference,
            )
        return self._store.resolve_task_plan_step_recovery(
            task_id,
            worker_id,
            canonical_plan,
            step_id,
            expected_version=expected_version,
            resolution=resolution,
            resolution_reference=resolution_reference,
            step_result=step_result,
            actor_id=actor_id,
        )
