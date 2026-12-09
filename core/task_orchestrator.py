"""Trusted, resumable orchestration for validated Yuki task plans."""
from __future__ import annotations
import json
import hashlib
from collections.abc import Callable, Mapping
from typing import Any
from core.task_plan import ready_task_steps, validate_task_plan
from yuki_agent_runtime import TaskStore

class TaskOrchestrator:
    """Execute ready steps using only an application-owned handler registry."""
    def __init__(self, *, task_store: TaskStore, handlers: Mapping[str, Callable],
                 max_steps_per_run: int = 32, max_result_bytes: int = 16384):
        if not isinstance(task_store, TaskStore):
            raise TypeError("task_store must be a TaskStore")
        if not isinstance(handlers, Mapping) or not handlers:
            raise ValueError("handlers must be a non-empty trusted mapping")
        normalized = {}
        for step_id, handler in handlers.items():
            if (not isinstance(step_id, str) or not step_id.strip()
                    or len(step_id) > 64 or not callable(handler)):
                raise ValueError("invalid registered step handler")
            normalized[step_id] = handler
        if type(max_steps_per_run) is not int or not 1 <= max_steps_per_run <= 32:
            raise ValueError("max_steps_per_run must be between 1 and 32")
        if type(max_result_bytes) is not int or not 1 <= max_result_bytes <= 65536:
            raise ValueError("max_result_bytes must be between 1 and 65536")
        self._store, self._handlers = task_store, normalized
        self._max_steps, self._max_result_bytes = max_steps_per_run, max_result_bytes

    def run(self, task_id: str, worker_id: str, plan: Mapping[str, Any], *,
            context: Mapping[str, Any] | None = None,
            cancel_check: Callable[[], bool] = lambda: False,
            on_step_event: Callable = lambda *_: None) -> dict[str, Any]:
        """Run bounded ready steps while the caller holds the task lease.

        Handlers receive a stable task/step idempotency key. Any external side
        effect must honor that key because a worker can crash after the effect
        succeeds but before its checkpoint transaction commits. Plan data never
        selects a handler or grants tool permissions.
        """
        canonical = validate_task_plan(plan)
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be non-empty text")
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        if context is None:
            context = {}
        if not isinstance(context, Mapping):
            raise TypeError("context must be an object")
        # Handlers are extension points: give each one detached JSON snapshots
        # so nested mutations cannot rewrite the canonical plan, caller context,
        # or previously committed step results.
        try:
            context_json = json.dumps(dict(context), ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":"), allow_nan=False)
            if len(context_json.encode("utf-8")) > 65536:
                raise ValueError("task context exceeds 65536 bytes")
            safe_context = json.loads(context_json)
        except (TypeError, ValueError) as exc:
            raise ValueError("task context must be bounded finite JSON data") from exc
        if not callable(cancel_check) or not callable(on_step_event):
            raise TypeError("callbacks must be callable")

        # Persist immutable plan identity before invoking any step handler.
        record = self._store.initialize_task_plan(task_id, worker_id, canonical)
        version = record["version"]
        checkpoint = record["checkpoint"]
        state = checkpoint["working_state"]
        completed = state.get("task_plan_completed_step_ids", [])
        if not isinstance(completed, list):
            raise ValueError("stored task-plan progress is malformed")

        # Check immutable plan identity before dispatching any handler. Checking
        # only at checkpoint commit would permit a changed plan to cause an
        # external side effect before the mismatch is detected.
        stored_plan_digest = state.get("task_plan_digest")
        plan_digest = hashlib.sha256(
            json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        if stored_plan_digest is not None and stored_plan_digest != plan_digest:
            raise ValueError("task plan changed after progress was recorded")
        if completed and stored_plan_digest is None:
            raise ValueError("task checkpoint is missing its immutable plan identity")

        executed = 0
        while executed < self._max_steps:
            if cancel_check():
                return {"status": "cancelled", "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            ready = ready_task_steps(canonical, completed)
            if not ready:
                status = "completed" if len(completed) == len(canonical["steps"]) else "blocked"
                return {"status": status, "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            step = ready[0]
            handler = self._handlers.get(step["id"])
            if handler is None:
                return {"status": "handler_unavailable", "step_id": step["id"],
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            prior_results = state.get("task_plan_step_results", {})
            if not isinstance(prior_results, dict):
                raise ValueError("stored step results are malformed")
            on_step_event("step_started", {"step_id": step["id"]})
            try:
                safe_step = json.loads(json.dumps(step, ensure_ascii=False, sort_keys=True,
                                                  separators=(",", ":"), allow_nan=False))
                safe_prior_results = json.loads(json.dumps(
                    prior_results, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False))
            except (TypeError, ValueError) as exc:
                raise ValueError("stored task execution data is not valid JSON") from exc
            outcome = handler(step=safe_step, context=json.loads(json.dumps(safe_context)),
                              prior_results=safe_prior_results, cancel_check=cancel_check,
                              task_id=task_id, idempotency_key=task_id + ":" + step["id"])
            if not isinstance(outcome, Mapping) or outcome.get("status") != "completed":
                return {"status": "step_not_completed", "step_id": step["id"],
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            try:
                encoded = json.dumps(dict(outcome), ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ValueError("step result must be finite JSON data") from exc
            if len(encoded.encode("utf-8")) > self._max_result_bytes:
                raise ValueError("step result exceeds configured size limit")
            if cancel_check():
                return {"status": "cancelled", "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}

            advanced = self._store.complete_task_plan_step(
                task_id, worker_id, canonical, step["id"],
                expected_version=version, step_result=json.loads(encoded))
            version, checkpoint = advanced["version"], advanced["checkpoint"]
            state = checkpoint["working_state"]
            completed = state["task_plan_completed_step_ids"]
            executed += 1
            on_step_event("step_completed", {"step_id": step["id"],
                                              "checkpoint_version": version})
        return {"status": "yielded", "completed_step_ids": list(completed),
                "executed_this_run": executed, "checkpoint_version": version}
