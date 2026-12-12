"""Registered-handler-only worker coordinator for durable Yuki tasks.

The coordinator never interprets task payloads as code, tool names, or executable
instructions. Task types select only handlers supplied by trusted application
composition. Long-running handlers must cooperatively call cancel_check and
emit events so the coordinator can renew the lease.
"""
from __future__ import annotations

import json
import threading
import secrets
from typing import Any, Callable, Mapping

from yuki_agent_runtime import TaskStore


TaskHandler = Callable[..., Any]


class RetryableTaskError(Exception):
    """Handler signal that replay is safe within the task attempt budget.

    Raise only when external effects are protected by stable idempotency keys.
    TaskStore still fences ambiguous approved-tool outcomes.
    """


class TaskWorkerCoordinator:
    """Claim and execute one task through an explicit task-type allow-list."""

    def __init__(
        self,
        *,
        task_store: TaskStore,
        worker_id: str,
        handlers: Mapping[str, TaskHandler],
        lease_seconds: int = 60,
        max_result_bytes: int = 64_000,
    ) -> None:
        if not isinstance(task_store, TaskStore):
            raise TypeError("task_store must be a TaskStore")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id must be non-empty text of at most 200 characters")
        if not isinstance(handlers, Mapping) or not handlers:
            raise ValueError("handlers must be a non-empty trusted mapping")
        normalized = {}
        for task_type, handler in handlers.items():
            if (not isinstance(task_type, str) or not task_type.strip()
                    or len(task_type) > 120 or not callable(handler)):
                raise ValueError("each task type must map to a callable registered handler")
            if task_type in normalized:
                raise ValueError("duplicate task type")
            normalized[task_type] = handler
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        if type(max_result_bytes) is not int or not 1 <= max_result_bytes <= 1_000_000:
            raise ValueError("max_result_bytes must be between 1 and 1000000")
        self._store = task_store
        self.worker_id = worker_id.strip()
        self._handlers = normalized
        self.lease_seconds = lease_seconds
        self.max_result_bytes = max_result_bytes

    def run_once(
        self, *, owner_id: str | None = None, session_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Claim one task, optionally restricted to an exact owner/session scope."""
        # A worker label is operational metadata, not a lease identity. Give
        # every claim a fresh opaque ID so a restarted/reused worker label can
        # never authorize writes from an earlier execution attempt.
        lease_worker_id = self.worker_id[:160] + ":" + secrets.token_urlsafe(24)
        if owner_id is None and session_id is None:
            task = self._store.claim_next(
                lease_worker_id, lease_seconds=self.lease_seconds,
            )
        else:
            task = self._store.claim_next(
                lease_worker_id, lease_seconds=self.lease_seconds,
                owner_id=owner_id, session_id=session_id,
            )
        if task is None:
            return None
        lease_worker_id = task["worker_id"]
        task_id = task["id"]
        task_type = task["task_type"]
        task_payload = task.get("payload")
        is_task_plan = isinstance(task_payload, Mapping) and "task_plan" in task_payload
        handler = self._handlers.get(task_type)
        if handler is None:
            failed = self._store.fail(
                task_id, lease_worker_id, "task type has no registered worker handler",
                retryable=False,
            )
            return {"status": failed["status"], "task_id": task_id,
                    "reason": "unregistered_task_type"}

        heartbeat_stop = threading.Event()
        lease_lost = threading.Event()
        heartbeat_interval = max(0.25, self.lease_seconds / 3)

        def maintain_lease() -> None:
            while not heartbeat_stop.wait(heartbeat_interval):
                try:
                    self._store.heartbeat(
                        task_id, lease_worker_id, lease_seconds=self.lease_seconds
                    )
                except Exception:
                    lease_lost.set()
                    heartbeat_stop.set()
                    return

        heartbeat_thread = threading.Thread(
            target=maintain_lease,
            name="yuki-task-lease-" + task_id[:8],
            daemon=True,
        )
        heartbeat_thread.start()

        def cancel_check() -> bool:
            return lease_lost.is_set() or self._store.worker_should_stop(
                task_id, lease_worker_id
            )

        def on_event(event: str, details: dict[str, Any] | None = None) -> None:
            if lease_lost.is_set():
                raise RuntimeError("worker lease was lost")
            self._store.record_execution_event(
                task_id, lease_worker_id, event, details or {}
            )

        try:
            # The handler is selected solely by task_type from this constructor's
            # trusted registry. Payload is data, never imported or executed.
            result = handler(task, cancel_check=cancel_check, on_event=on_event)
            persisted_after_handler = self._store.get(task_id)
            if (
                persisted_after_handler is not None
                and persisted_after_handler.get("status") in {"succeeded", "failed", "cancelled"}
            ):
                return {
                    "status": persisted_after_handler["status"],
                    "task_id": task_id,
                }
            if isinstance(result, Mapping) and result.get("status") == "recovery_required":
                recovery = {
                    "status": "recovery_required",
                    "task_id": task_id,
                    "reason": result.get("reason", "handler_requires_recovery"),
                }
                # Preserve only a bounded exception class identifier. Never
                # propagate exception messages, tracebacks, or handler payloads.
                error_type = result.get("error_type")
                if (
                    isinstance(error_type, str)
                    and len(error_type) <= 80
                    and error_type.isidentifier()
                ):
                    recovery["error_type"] = error_type
                return recovery
            if (
                (isinstance(result, Mapping) and result.get("status") == "approval_pending")
                or getattr(result, "status", None) == "approval_pending"
            ):
                # AgentExecutionLoop returns a typed AgentExecutionResult, while
                # simpler task handlers may return a mapping. In either case, only
                # accept the handoff if TaskStore atomically persisted the pending
                # approval and released this worker's lease.
                persisted = self._store.get(task_id)
                if persisted is not None and persisted.get("status") == "cancelled":
                    return {"status": "cancelled", "task_id": task_id}
                if (
                    persisted is None
                    or persisted.get("status") != "queued"
                    or not persisted.get("awaiting_tool_approval")
                    or persisted.get("worker_id") is not None
                ):
                    raise ValueError("approval handoff was not durably persisted")
                return {"status": "approval_pending", "task_id": task_id}
            if lease_lost.is_set():
                return {"status": "recovery_required", "task_id": task_id,
                        "reason": "worker_lost_lease"}
            if self._store.worker_should_stop(task_id, lease_worker_id):
                finished = self._store.finish_cancelled(task_id, lease_worker_id)
                return {"status": finished["status"], "task_id": task_id}
            encoded = json.dumps(
                result, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
            if len(encoded.encode("utf-8")) > self.max_result_bytes:
                raise ValueError("task result exceeds the configured storage limit")
            finished = self._store.complete(task_id, lease_worker_id, result)
            return {"status": finished["status"], "task_id": task_id}
        except RetryableTaskError:
            if is_task_plan:
                # A plan may be retried only after its trusted orchestrator has
                # atomically cleared the exact pending intent using the dispatch
                # nonce. Any remaining pending marker is an uncertain side effect.
                try:
                    checkpoint_record = self._store.get_checkpoint(task_id, lease_worker_id)
                except Exception:
                    checkpoint_record = None
                if (checkpoint_record is None
                        or checkpoint_record["checkpoint"].get("pending_step_id") is not None):
                    return {"status": "recovery_required", "task_id": task_id,
                            "reason": "task_plan_worker_interrupted"}
            # A failed heartbeat makes ownership uncertain. Even an explicitly
            # retryable handler error must not requeue work while lease state is
            # uncertain; a handler may already have produced external effects.
            if lease_lost.is_set():
                return {"status": "recovery_required", "task_id": task_id,
                        "reason": "worker_lost_lease"}
            # Retry is opt-in and bounded by TaskStore's attempt/deadline policy.
            try:
                failed = self._store.fail(
                    task_id, lease_worker_id,
                    "retryable worker failure: RetryableTaskError",
                    retryable=True,
                )
                return {"status": failed["status"], "task_id": task_id,
                        "reason": "retryable_handler_failure"}
            except Exception:
                # A failed state transition, including storage errors, does not
                # prove that retry or failure was persisted. Leave reconciliation
                # to recovery instead of crashing the worker process.
                return {"status": "recovery_required", "task_id": task_id,
                        "reason": "worker_state_transition_failed"}
        except Exception as exc:
            if is_task_plan:
                # Before dispatch, a plan failure has no external side effect
                # to reconcile. After dispatch, the durable pending marker is
                # authoritative and must remain fenced for recovery.
                try:
                    checkpoint_record = self._store.get_checkpoint(task_id, lease_worker_id)
                    pending = (
                        checkpoint_record is not None
                        and checkpoint_record["checkpoint"].get("pending_step_id") is not None
                    )
                except Exception:
                    pending = True
                if pending:
                    return {"status": "recovery_required", "task_id": task_id,
                            "reason": "task_plan_worker_interrupted",
                            "error_type": type(exc).__name__}
                try:
                    failed = self._store.fail(
                        task_id, lease_worker_id,
                        "task-plan handler failed before dispatch: " + type(exc).__name__,
                        retryable=False,
                    )
                    return {"status": failed["status"], "task_id": task_id,
                            "reason": "handler_failed"}
                except Exception:
                    return {"status": "recovery_required", "task_id": task_id,
                            "reason": "worker_state_transition_failed"}
            # Do not mutate task state after a heartbeat failure: the worker may
            # no longer own the lease, and retry/failure transitions could race
            # a replacement worker or hide an ambiguous external side effect.
            if lease_lost.is_set():
                return {"status": "recovery_required", "task_id": task_id,
                        "reason": "worker_lost_lease"}
            # Unclassified failures may follow partial external effects.
            try:
                failed = self._store.fail(
                    task_id, lease_worker_id,
                    "worker handler failed: " + type(exc).__name__,
                    retryable=False,
                )
                return {"status": failed["status"], "task_id": task_id,
                        "reason": "handler_failed"}
            except Exception:
                # A failed state transition, including storage errors, does not
                # prove that retry or failure was persisted. Leave reconciliation
                # to recovery instead of crashing the worker process.
                return {"status": "recovery_required", "task_id": task_id,
                        "reason": "worker_state_transition_failed"}
        finally:
            heartbeat_stop.set()
            # SQLite operations may remain blocked for the configured busy
            # timeout. Do not return while the heartbeat can still be running:
            # a late renewal would outlive this task attempt's lifecycle.
            # The heartbeat may already be inside a store operation when
            # stop is signalled. Returning before it exits would let that late
            # operation renew a lease after this attempt has ended. TaskStore
            # bounds SQLite lock waits with busy_timeout_ms, so wait for the
            # in-flight operation to finish before releasing this worker slot.
            heartbeat_thread.join()
