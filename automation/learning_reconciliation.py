"""Bounded, explicitly invoked learning-event reconciliation worker.

The host scheduler supplies authenticated owner identifiers. This worker does
not enumerate accounts, start itself, execute tasks, or change model weights.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Callable

from automation.task_runtime import LearningReconciliationCancelled


class LearningReconciliationWorkerError(RuntimeError):
    """A bounded learning reconciliation batch could not be completed."""


class LearningReconciliationWorker:
    """Run owner-scoped durable event reconciliation under host supervision."""

    def __init__(
        self, task_runtime: Any, *, owner_authorizer: Callable[[str], bool],
        max_owners_per_run: int = 100,
    ):
        if not callable(getattr(task_runtime, "reconcile_learning_events", None)):
            raise TypeError("task_runtime_must_support_learning_reconciliation")
        if not callable(owner_authorizer):
            raise TypeError("owner_authorizer_must_be_callable")
        if type(max_owners_per_run) is not int or not 1 <= max_owners_per_run <= 1000:
            raise ValueError("max_owners_per_run_out_of_range")
        self._task_runtime = task_runtime
        self._owner_authorizer = owner_authorizer
        self._max_owners = max_owners_per_run
        self._closed = False

    def run_once(
        self, owner_ids: Iterable[str], *, batch_size: int = 100,
        should_continue: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Process one bounded pass for explicitly supplied authenticated owners.

        A failure aborts the pass and propagates so the scheduler can alert and
        retry. The underlying durable per-owner cursor and idempotent source
        event IDs make retries safe. No implicit owner discovery is performed.
        """
        if self._closed:
            raise LearningReconciliationWorkerError("worker_closed")
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError("batch_size_out_of_range")
        if isinstance(owner_ids, (str, bytes)):
            raise TypeError("owner_ids_must_be_an_iterable_of_owner_identifiers")
        if should_continue is not None and not callable(should_continue):
            raise TypeError("should_continue_must_be_callable")

        def check_continuation() -> None:
            if should_continue is None:
                return
            check_failed = False
            try:
                keep_running = should_continue()
            except Exception:
                # Raise after leaving the except block so __context__ does not
                # retain a supervisor exception that may contain secrets.
                check_failed = True
            if check_failed:
                raise LearningReconciliationWorkerError(
                    "reconciliation_cancellation_check_failed",
                )
            if keep_running is not True:
                raise LearningReconciliationWorkerError("reconciliation_cancelled")
        totals = {"owners": 0, "scanned": 0, "recorded": 0, "skipped": 0}
        seen: set[str] = set()
        inspected = 0
        for owner_id in owner_ids:
            check_continuation()
            inspected += 1
            if inspected > self._max_owners * 10:
                raise LearningReconciliationWorkerError("owner_input_scan_limit_exceeded")
            if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
                raise ValueError("owner_identifier_invalid")
            owner_id = owner_id.strip()
            if owner_id in seen:
                continue
            if totals["owners"] >= self._max_owners:
                raise LearningReconciliationWorkerError("owner_batch_limit_exceeded")
            seen.add(owner_id)
            authorization_failed = False
            try:
                authorized = self._owner_authorizer(owner_id)
            except Exception:
                # Do not retain the provider exception as an implicit context:
                # it may contain owner identifiers or identity-service details.
                authorization_failed = True
            else:
                if authorized is not True:
                    raise LearningReconciliationWorkerError("owner_not_authorized")
            if authorization_failed:
                raise LearningReconciliationWorkerError("owner_authorization_failed")

            # Recheck after authorization so a lease loss or shutdown that
            # happened during the authorization call cannot start new work.
            check_continuation()
            reconciliation_failed = False
            try:
                guarded_reconcile = getattr(
                    self._task_runtime, "reconcile_learning_events_with_guard", None,
                )
                if should_continue is not None and callable(guarded_reconcile):
                    result = guarded_reconcile(
                        actor_id=owner_id, limit=batch_size,
                        should_continue=check_continuation,
                    )
                else:
                    result = self._task_runtime.reconcile_learning_events(
                        actor_id=owner_id, limit=batch_size,
                    )
            except LearningReconciliationCancelled:
                raise LearningReconciliationWorkerError(
                    "reconciliation_cancelled",
                ) from None
            except Exception:
                # Raise after leaving the except block so the underlying
                # exception is not retained as __context__ or exposed by a
                # traceback. Correlation belongs in protected host telemetry.
                reconciliation_failed = True
            if reconciliation_failed:
                raise LearningReconciliationWorkerError("owner_reconciliation_failed")
            required = {"scanned", "recorded", "skipped", "last_event_id"}
            if not isinstance(result, dict) or not required.issubset(result):
                raise LearningReconciliationWorkerError("reconciliation_result_invalid")
            for key in ("scanned", "recorded", "skipped"):
                value = result[key]
                if type(value) is not int or value < 0 or value > batch_size:
                    raise LearningReconciliationWorkerError("reconciliation_count_invalid")
                totals[key] += value
            last_event_id = result["last_event_id"]
            if type(last_event_id) is not int or last_event_id < 0:
                raise LearningReconciliationWorkerError("reconciliation_cursor_invalid")
            if result["recorded"] + result["skipped"] > result["scanned"]:
                raise LearningReconciliationWorkerError("reconciliation_counts_inconsistent")
            totals["owners"] += 1
        return totals

    def close(self) -> None:
        """Disable further runs; the worker owns no external resources."""
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed
