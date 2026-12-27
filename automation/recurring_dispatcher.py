"""Idempotent handoff from recurring occurrences to durable workflow runs.

This dispatcher only enqueues validated workflows. It never executes steps,
 approves runs, or starts a scheduler. The host must supply a trusted owner ID.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from automation.recurring_automation_store import RecurringAutomationStore
from automation.workflow_store import WorkflowRunStore


@dataclass(frozen=True)
class RecurringDispatchResult:
    occurrence_id: str
    state: str
    workflow_run_id: str | None = None
    error_code: str | None = None


class RecurringTaskDispatcher:
    """Publish pending occurrences using occurrence-scoped workflow idempotency."""

    def __init__(self, recurring_store: RecurringAutomationStore, workflow_store: WorkflowRunStore) -> None:
        if not isinstance(recurring_store, RecurringAutomationStore):
            raise TypeError("recurring_store_must_be_RecurringAutomationStore")
        if not isinstance(workflow_store, WorkflowRunStore):
            raise TypeError("workflow_store_must_be_WorkflowRunStore")
        self.recurring_store = recurring_store
        self.workflow_store = workflow_store

    def run_once(
        self, *, owner_id: str, limit: int = 25,
        before_dispatch: Callable[[], None] | None = None,
    ) -> list[RecurringDispatchResult]:
        """Enqueue bounded occurrences, rechecking host authority before each one."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit_must_be_between_1_and_100")
        if before_dispatch is not None and not callable(before_dispatch):
            raise TypeError("before_dispatch_must_be_callable")
        pending = self.recurring_store.list_pending_occurrences(owner_id=owner_id, limit=limit)
        results: list[RecurringDispatchResult] = []
        for occurrence in pending:
            # Keep this outside the per-item recovery block: a revoked owner or
            # shutdown signal must stop the batch, not be downgraded to a retry.
            if before_dispatch is not None:
                before_dispatch()
            try:
                schedule = self.recurring_store.get(owner_id=owner_id, schedule_id=occurrence.schedule_id)
                if schedule is None:
                    results.append(RecurringDispatchResult(occurrence.occurrence_id, "retryable_failure", error_code="schedule_not_found"))
                    continue
                if schedule.workflow_definition is None:
                    results.append(RecurringDispatchResult(occurrence.occurrence_id, "blocked_configuration", error_code="workflow_definition_missing"))
                    continue
                # Defence in depth: legacy/directly-created schedule rows must
                # not bypass the API's per-occurrence approval requirement.
                if any(
                    not isinstance(step, dict)
                    or step.get("requires_approval", True) is not True
                    for step in schedule.workflow_definition
                ):
                    results.append(RecurringDispatchResult(
                        occurrence.occurrence_id, "blocked_configuration",
                        error_code="recurring_workflow_approval_required",
                    ))
                    continue
                workflow = self.workflow_store.create(
                    idempotency_key="recurring:" + occurrence.occurrence_id,
                    workflow_name=schedule.name,
                    definition=schedule.workflow_definition,
                    owner_id=owner_id,
                    erasure_fence=self.recurring_store.erasure_fence,
                )
                acknowledged = self.recurring_store.mark_enqueued(owner_id=owner_id, occurrence_id=occurrence.occurrence_id)
                results.append(RecurringDispatchResult(acknowledged.occurrence_id, acknowledged.state, workflow_run_id=workflow.run_id))
            except Exception as exc:
                # Keep the outbox item pending; replay uses the same immutable idempotency key.
                results.append(RecurringDispatchResult(occurrence.occurrence_id, "retryable_failure", error_code=type(exc).__name__))
        return results
