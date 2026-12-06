"""Bounded dispatcher for recurring occurrences and host-allowlisted handlers.

This module coordinates claims and outcomes. The host remains responsible for
providing handlers that enforce their own execution deadline/resource boundary.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from automation.recurring_job_store import RecurringJobStore, RecurringOccurrence
from automation.recurring_execution_policy import RecurringExecutionDecision


@dataclass(frozen=True)
class RecurringDispatchReport:
    claimed: int
    succeeded: int
    failed: int
    lease_lost: int
    interrupted: bool


class RecurringTaskDispatcher:
    """Dispatch only task types registered by trusted application composition."""

    def __init__(
        self,
        *,
        store: RecurringJobStore,
        handlers: Mapping[str, Callable[[dict[str, Any], str], bytes]],
        authorize: Callable[[Any, str, str], bool],
        execute: Callable[[Callable, dict[str, Any], str, int], bytes],
        policy_check: Callable[[Any, str, RecurringOccurrence], RecurringExecutionDecision],
        max_handler_seconds: int = 300,
        max_batch: int = 20,
    ) -> None:
        if not isinstance(store, RecurringJobStore):
            raise TypeError("a RecurringJobStore is required")
        if not isinstance(handlers, Mapping) or not handlers:
            raise TypeError("a non-empty trusted handler mapping is required")
        if not callable(authorize) or not callable(execute) or not callable(policy_check):
            raise TypeError("trusted authorization, policy and bounded execution callbacks are required")
        if type(max_handler_seconds) is not int or not 1 <= max_handler_seconds <= 3585:
            raise ValueError("max_handler_seconds must be from 1 to 3585")
        if type(max_batch) is not int or not 1 <= max_batch <= 100:
            raise ValueError("max_batch must be from 1 to 100")
        normalized: dict[str, Callable] = {}
        for task_type, handler in handlers.items():
            if task_type not in store.allowed_task_types or not callable(handler):
                raise ValueError("handler registry contains an unapproved task type or handler")
            normalized[task_type] = handler
        self._store = store
        self._handlers = normalized
        self._authorize = authorize
        self._execute = execute
        self._policy_check = policy_check
        self._max_handler_seconds = max_handler_seconds
        self._max_batch = max_batch

    def run_cycle(
        self,
        *,
        actor: Any,
        workspace_id: str,
        limit: int = 10,
        should_stop: Callable[[], bool] | None = None,
    ) -> RecurringDispatchReport:
        if type(limit) is not int or not 1 <= limit <= self._max_batch:
            raise ValueError("limit exceeds configured dispatcher batch")
        try:
            authorized = self._authorize(actor, "automation:run", workspace_id) is True
        except Exception:
            authorized = False
        if not authorized:
            raise PermissionError("recurring automation dispatch denied")
        if should_stop is not None and not callable(should_stop):
            raise TypeError("should_stop must be callable")
        succeeded = failed = lease_lost = claimed_count = 0
        interrupted = False
        lease_seconds = self._max_handler_seconds + 15
        # Claim only when ready to execute. Batch-claiming would leave later
        # occurrences unrenewed while an earlier handler consumes its lease.
        while claimed_count < limit:
            if should_stop is not None:
                try:
                    stop = should_stop()
                except Exception:
                    stop = True
                if type(stop) is not bool:
                    stop = True
                if stop:
                    interrupted = True
                    break
            claims = self._store.claim_due(
                actor=actor, workspace_id=workspace_id, limit=1,
                lease_seconds=lease_seconds,
            )
            if not claims:
                break
            occurrence = claims[0]
            claimed_count += 1
            if not self._store.heartbeat(
                actor=actor, workspace_id=workspace_id,
                occurrence_id=occurrence.occurrence_id,
                lease_token=occurrence.lease_token,
                lease_seconds=lease_seconds,
            ):
                lease_lost += 1
                continue
            handler = self._handlers.get(occurrence.task_type)
            if handler is None:
                completed = self._store.finish(
                    actor=actor, workspace_id=workspace_id,
                    occurrence_id=occurrence.occurrence_id,
                    lease_token=occurrence.lease_token, status="failed",
                    outcome_category="policy_denied",
                )
                if completed:
                    failed += 1
                else:
                    lease_lost += 1
                continue
            try:
                decision = self._policy_check(actor, workspace_id, occurrence)
            except Exception:
                decision = None
            if not isinstance(decision, RecurringExecutionDecision) or decision.allowed is not True:
                completed = self._store.finish(
                    actor=actor, workspace_id=workspace_id,
                    occurrence_id=occurrence.occurrence_id,
                    lease_token=occurrence.lease_token, status="failed",
                    outcome_category="policy_denied",
                )
                if completed:
                    failed += 1
                else:
                    lease_lost += 1
                continue
            try:
                result = self._execute(
                    handler, dict(occurrence.input_data),
                    occurrence.occurrence_id, self._max_handler_seconds,
                )
                if not isinstance(result, bytes) or not result or len(result) > 4 * 1024 * 1024:
                    status = "failed"
                    category = "handler_failed"
                    payload = None
                else:
                    status = "succeeded"
                    category = "none"
                    payload = result
            except TimeoutError:
                status = "failed"
                category = "deadline_exceeded"
                payload = None
            except Exception:
                status = "failed"
                category = "handler_failed"
                payload = None
            completed = self._store.finish(
                actor=actor, workspace_id=workspace_id,
                occurrence_id=occurrence.occurrence_id,
                lease_token=occurrence.lease_token, status=status,
                outcome_category=category, result_bytes=payload,
            )
            if not completed:
                lease_lost += 1
            elif status == "succeeded":
                succeeded += 1
            else:
                failed += 1
        return RecurringDispatchReport(
            claimed=claimed_count, succeeded=succeeded, failed=failed,
            lease_lost=lease_lost, interrupted=interrupted,
        )
