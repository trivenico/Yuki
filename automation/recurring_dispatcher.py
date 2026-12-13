"""Bounded recurring-occurrence to workflow-run handoff.

This dispatcher performs durable, idempotent enqueueing only. It does not
execute workflow steps, approve runs, or start a background thread.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from automation.recurring_job_store import RecurringJobStore
from automation.workflow_store import WorkflowRunStore


@dataclass(frozen=True)
class DispatchResult:
    occurrence_id: str
    state: str
    workflow_run_id: str | None = None
    error_code: str | None = None


class RecurringTaskDispatcher:
    """Create queued workflow runs for leased recurring occurrences.

    The workflow store's unique idempotency key makes a retry after a crash
    between workflow creation and occurrence acknowledgement return the same
    workflow run. Approval requirements are preserved from the saved definition.
    """

    def __init__(
        self,
        recurring_store: RecurringJobStore,
        workflow_store: WorkflowRunStore,
    ) -> None:
        if not isinstance(recurring_store, RecurringJobStore):
            raise TypeError("recurring_store must be a RecurringJobStore.")
        if not isinstance(workflow_store, WorkflowRunStore):
            raise TypeError("workflow_store must be a WorkflowRunStore.")
        self.recurring_store = recurring_store
        self.workflow_store = workflow_store

    def run_once(
        self,
        *,
        worker_id: str,
        now: datetime | None = None,
        lease_seconds: int = 60,
        limit: int = 25,
    ) -> list[DispatchResult]:
        """Claim and hand off at most the requested number of occurrences."""
        occurrences = self.recurring_store.claim_due(
            worker_id=worker_id,
            now=now,
            lease_seconds=lease_seconds,
            limit=limit,
        )
        results: list[DispatchResult] = []
        for occurrence in occurrences:
            try:
                job = self.recurring_store.get(occurrence.job_id)
                if job is None:
                    raise LookupError("recurring_job_not_found")
                workflow = self.workflow_store.create(
                    idempotency_key=occurrence.idempotency_key,
                    workflow_name=job.name,
                    definition=job.workflow_definition,
                )
                acknowledged = self.recurring_store.mark_dispatched(
                    occurrence.occurrence_id,
                    worker_id=worker_id,
                    now=now,
                )
                results.append(DispatchResult(
                    occurrence_id=acknowledged.occurrence_id,
                    state=acknowledged.state,
                    workflow_run_id=workflow.run_id,
                ))
            except Exception as exc:
                # Leave the lease to expire and be reclaimed. If workflow
                # creation already committed, the next attempt reuses its key.
                results.append(DispatchResult(
                    occurrence_id=occurrence.occurrence_id,
                    state="retryable_failure",
                    error_code=type(exc).__name__,
                ))
        return results
