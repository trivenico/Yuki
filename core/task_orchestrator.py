"""Trusted, resumable orchestration for validated Yuki task plans."""
from __future__ import annotations
import json
import hashlib
import secrets
from collections.abc import Callable, Mapping
from typing import Any
from core.task_plan import ready_task_steps, validate_task_plan
from core.task_plan_results import build_step_result_record, validate_step_result_record
from core.task_worker_coordinator import RetryableTaskError
from yuki_agent_runtime import TaskStore

def _validate_resumed_plan_state(
    plan: Mapping[str, Any], checkpoint: Mapping[str, Any], *,
    task_id: str, plan_digest: str, max_result_bytes: int,
) -> list[str]:
    """Fail closed on any inconsistent persisted plan progress before dispatch."""
    state = checkpoint["working_state"]
    completed = state.get("task_plan_completed_step_ids", [])
    results = state.get("task_plan_step_results", {})
    if not isinstance(completed, list) or not isinstance(results, dict):
        raise ValueError("stored task-plan progress or results are malformed")
    if completed or results:
        if state.get("task_plan_schema_version") != 1 or type(state.get("task_plan_schema_version")) is not int:
            raise ValueError("stored task-plan progress has an unsupported schema")
    if set(results) != set(completed):
        raise ValueError("stored task-plan completed IDs and result records disagree")

    # Completion order must be a valid deterministic sequence of ready steps.
    # This also proves every completed step's dependencies were completed first.
    validated_prefix: list[str] = []
    for completed_id in completed:
        ready = ready_task_steps(plan, validated_prefix)
        if not ready or ready[0]["id"] != completed_id:
            raise ValueError("stored task-plan progress is not dependency-consistent")
        record = validate_step_result_record(
            results[completed_id], task_id=task_id, step_id=completed_id,
            plan_digest=plan_digest, max_bytes=max_result_bytes,
        )
        if record["step_id"] != completed_id:
            raise ValueError("stored task-plan result identity is inconsistent")
        validated_prefix.append(completed_id)

    pending = checkpoint["pending_step_id"]
    nonce_digest = state.get("task_plan_dispatch_nonce_sha256")
    if pending is None:
        if nonce_digest is not None:
            raise ValueError("stored task-plan dispatch capability has no pending step")
    else:
        ready = ready_task_steps(plan, validated_prefix)
        if not ready or ready[0]["id"] != pending:
            raise ValueError("stored task-plan pending step is not dependency-ready")
        if (not isinstance(nonce_digest, str) or len(nonce_digest) != 64
                or any(char not in "0123456789abcdef" for char in nonce_digest)):
            raise ValueError("stored task-plan pending dispatch has an invalid capability digest")
    return validated_prefix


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

    @property
    def registered_step_ids(self) -> frozenset[str]:
        """Expose handler identifiers, never callable objects, to trusted compilers."""
        return frozenset(self._handlers)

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
            safe_context = json.loads(context_json)
        except (TypeError, ValueError) as exc:
            raise ValueError("task context must be bounded finite JSON data") from exc
        if len(context_json.encode("utf-8")) > 65536:
            raise ValueError("task context exceeds 65536 bytes")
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
        completed = _validate_resumed_plan_state(
            canonical, checkpoint, task_id=task_id, plan_digest=plan_digest,
            max_result_bytes=self._max_result_bytes,
        )

        # A pending step means a prior worker crossed the dispatch boundary but
        # did not durably commit completion. Its external outcome is unknowable:
        # never invoke it again automatically, even with the same idempotency key.
        pending_step_id = checkpoint.get("pending_step_id")
        if pending_step_id is not None:
            return {"status": "recovery_required", "step_id": pending_step_id,
                    "reason": "interrupted_step_outcome_unknown",
                    "completed_step_ids": list(completed),
                    "executed_this_run": 0, "checkpoint_version": version}

        executed = 0
        while True:
            if cancel_check():
                return {"status": "cancelled", "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            ready = ready_task_steps(canonical, completed)
            if not ready:
                status = "completed" if len(completed) == len(canonical["steps"]) else "blocked"
                outcome = {"status": status, "completed_step_ids": list(completed),
                           "executed_this_run": executed, "checkpoint_version": version}
                if status == "completed":
                    stored_results = state.get("task_plan_step_results", {})
                    if not isinstance(stored_results, dict):
                        raise ValueError("stored step results are malformed")
                    outcome["step_result_records"] = {}
                    outcome["step_result_records_omitted"] = []
                    context_result_bytes = 0
                    for item in canonical["steps"]:
                        step_id = item["id"]
                        if step_id not in stored_results:
                            raise ValueError("completed task plan is missing durable step results")
                        record = validate_step_result_record(
                            stored_results[step_id], task_id=task_id,
                            step_id=step_id, plan_digest=plan_digest,
                            max_bytes=self._max_result_bytes,
                        )
                        record_bytes = len(json.dumps(
                            record, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False,
                        ).encode("utf-8"))
                        # The full checkpoint remains authoritative. The terminal
                        # task-result projection is separately capped for safe
                        # retrieval by the Brain context provider.
                        if context_result_bytes + record_bytes <= 4_000:
                            outcome["step_result_records"][step_id] = record
                            context_result_bytes += record_bytes
                        else:
                            outcome["step_result_records_omitted"].append(step_id)
                return outcome
            if executed >= self._max_steps:
                return {"status": "yielded", "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            step = ready[0]
            handler = self._handlers.get(step["id"])
            if handler is None:
                return {"status": "handler_unavailable", "step_id": step["id"],
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            all_results = state.get("task_plan_step_results", {})
            if not isinstance(all_results, dict):
                raise ValueError("stored step results are malformed")
            # Expose only this step's declared dependencies. Every result is
            # identity- and digest-checked before trusted handler code receives it.
            dependency_results = {}
            for dependency_id in step["depends_on"]:
                if dependency_id not in completed or dependency_id not in all_results:
                    raise ValueError("completed task-plan dependency has no durable result")
                dependency_results[dependency_id] = validate_step_result_record(
                    all_results[dependency_id], task_id=task_id,
                    step_id=dependency_id, plan_digest=plan_digest,
                    max_bytes=self._max_result_bytes,
                )
            # Persist the dispatch intent before calling extension code. If the
            # process dies after this point, a replacement worker must reconcile
            # the external effect rather than replay the handler.
            dispatch_nonce = secrets.token_urlsafe(32)
            pending_state = json.loads(json.dumps(state, ensure_ascii=False,
                sort_keys=True, separators=(",", ":"), allow_nan=False))
            pending_state["task_plan_dispatch_nonce_sha256"] = hashlib.sha256(
                dispatch_nonce.encode("utf-8")
            ).hexdigest()
            pending_checkpoint = {
                "schema_version": 1,
                "completed_step_ids": list(checkpoint["completed_step_ids"]),
                "pending_step_id": step["id"],
                "working_state": pending_state,
            }
            try:
                pending_record = self._store.save_checkpoint(
                    task_id, worker_id, pending_checkpoint, expected_version=version,
                )
            except Exception:
                # No handler has run; let the worker's normal persistence
                # recovery path handle a failed intent write.
                raise
            version, checkpoint = pending_record["version"], pending_record["checkpoint"]
            state = checkpoint["working_state"]
            if cancel_check():
                # The durable intent now requires explicit reconciliation even
                # though this worker has not invoked the handler. Ordinary
                # checkpoint writes may never clear a pending step.
                return {"status": "recovery_required", "step_id": step["id"],
                        "reason": "cancelled_after_dispatch_intent_before_handler",
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            try:
                on_step_event("step_started", {"step_id": step["id"],
                                               "checkpoint_version": version})
            except Exception as exc:
                # The intent is durable, but the start event could not be
                # recorded. Do not invoke the handler: reconciliation must
                # decide whether this pending intent is safe to resolve.
                return {"status": "recovery_required", "step_id": step["id"],
                        "reason": "step_started_event_failed_after_intent",
                        "error_type": type(exc).__name__,
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            try:
                safe_step = json.loads(json.dumps(step, ensure_ascii=False, sort_keys=True,
                                                  separators=(",", ":"), allow_nan=False))
                safe_prior_results = json.loads(json.dumps(
                    dependency_results, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False))
            except Exception as exc:
                return {"status": "recovery_required", "step_id": step["id"],
                        "reason": "dispatch_preparation_failed_after_intent",
                        "error_type": type(exc).__name__,
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            try:
                outcome = handler(step=safe_step, context=json.loads(json.dumps(safe_context)),
                                  prior_results=safe_prior_results, cancel_check=cancel_check,
                                  task_id=task_id, idempotency_key=task_id + ":" + step["id"])
            except RetryableTaskError:
                # This explicit trusted-handler signal promises replay safety via
                # the stable idempotency key. Release only this exact pending
                # intent, with its nonce and checkpoint CAS, before task retry.
                self._store.release_task_plan_step_for_retry(
                    task_id, worker_id, step["id"],
                    expected_version=version, dispatch_nonce=dispatch_nonce,
                )
                raise
            except Exception as exc:
                return {"status": "recovery_required", "step_id": step["id"],
                        "reason": "step_handler_outcome_unknown",
                        "error_type": type(exc).__name__,
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            if not isinstance(outcome, Mapping) or outcome.get("status") != "completed":
                return {"status": "recovery_required", "step_id": step["id"],
                        "reason": "step_handler_outcome_not_confirmed",
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            try:
                encoded = json.dumps(dict(outcome), ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False)
            except (TypeError, ValueError) as exc:
                return {"status": "recovery_required", "step_id": step["id"],
                        "reason": "step_result_not_persistable",
                        "error_type": type(exc).__name__,
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            if len(encoded.encode("utf-8")) > self._max_result_bytes:
                return {"status": "recovery_required", "step_id": step["id"],
                        "reason": "step_result_exceeds_checkpoint_limit",
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            # Once the handler returned, cancellation cannot erase its
            # possible side effect. Keep the pending marker for reconciliation.
            if cancel_check():
                return {"status": "recovery_required", "step_id": step["id"],
                        "reason": "cancelled_after_step_dispatch",
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}

            try:
                result_record = build_step_result_record(
                    task_id=task_id, step_id=step["id"], plan_digest=plan_digest,
                    result=json.loads(encoded), origin="handler_execution",
                    max_bytes=self._max_result_bytes,
                )
                advanced = self._store.complete_task_plan_step(
                    task_id, worker_id, canonical, step["id"],
                    expected_version=version, dispatch_nonce=dispatch_nonce,
                    step_result=result_record)
            except Exception as exc:
                return {"status": "recovery_required", "step_id": step["id"],
                        "reason": "step_completion_checkpoint_failed",
                        "error_type": type(exc).__name__,
                        "completed_step_ids": list(completed),
                        "executed_this_run": executed, "checkpoint_version": version}
            version, checkpoint = advanced["version"], advanced["checkpoint"]
            state = checkpoint["working_state"]
            completed = state["task_plan_completed_step_ids"]
            executed += 1
            # The checkpoint/result commit above is authoritative. A
            # secondary progress-event failure must not turn a durably completed
            # side effect into a failed task (or make the step eligible to run
            # again). Started-event failures remain fail-closed before dispatch.
            try:
                on_step_event("step_completed", {"step_id": step["id"],
                                                  "checkpoint_version": version})
            except Exception:
                pass
        return {"status": "yielded", "completed_step_ids": list(completed),
                "executed_this_run": executed, "checkpoint_version": version}
