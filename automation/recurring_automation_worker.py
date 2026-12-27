"""Bounded, explicitly invoked recurring automation maintenance worker.

The host supplies trusted owner enumeration and authorization. Construction and
import have no side effects: this worker never starts a thread or scheduler.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Callable

from automation.recurring_automation_store import RecurringAutomationStore
from automation.recurring_dispatcher import (
    RecurringDispatchResult,
    RecurringTaskDispatcher,
)


class RecurringAutomationWorkerError(RuntimeError):
    """A recurring maintenance batch could not be safely completed."""


@dataclass(frozen=True)
class RecurringOwnerBatch:
    owner_id: str
    materialized_count: int
    dispatch_results: tuple[RecurringDispatchResult, ...]


class RecurringAutomationWorker:
    """Materialize and enqueue due work for explicitly authorized owners."""

    def __init__(
        self,
        recurring_store: RecurringAutomationStore,
        dispatcher: RecurringTaskDispatcher,
        *,
        owner_authorizer: Callable[[str], bool],
        max_owners_per_run: int = 50,
        max_schedules_per_owner: int = 10,
        max_catch_up_per_schedule: int = 10,
        dispatch_limit_per_owner: int = 50,
    ) -> None:
        if not isinstance(recurring_store, RecurringAutomationStore):
            raise TypeError("recurring_store_required")
        if not isinstance(dispatcher, RecurringTaskDispatcher):
            raise TypeError("recurring_dispatcher_required")
        if dispatcher.recurring_store is not recurring_store:
            raise ValueError("dispatcher_must_use_exact_recurring_store")
        if not callable(owner_authorizer):
            raise TypeError("owner_authorizer_must_be_callable")
        for name, value, upper in (
            ("max_owners_per_run", max_owners_per_run, 100),
            ("max_schedules_per_owner", max_schedules_per_owner, 100),
            ("max_catch_up_per_schedule", max_catch_up_per_schedule, 100),
            ("dispatch_limit_per_owner", dispatch_limit_per_owner, 100),
        ):
            if type(value) is not int or not 1 <= value <= upper:
                raise ValueError(f"{name}_out_of_range")
        self._store = recurring_store
        self._dispatcher = dispatcher
        self._authorize = owner_authorizer
        self._max_owners = max_owners_per_run
        self._max_schedules = max_schedules_per_owner
        self._max_catch_up = max_catch_up_per_schedule
        self._dispatch_limit = dispatch_limit_per_owner
        self._closed = False

    def run_once(
        self,
        owner_ids: Iterable[str],
        *,
        should_continue: Callable[[], bool] | None = None,
    ) -> tuple[RecurringOwnerBatch, ...]:
        """Process one bounded pass; retries are safe through occurrence IDs."""
        if self._closed:
            raise RecurringAutomationWorkerError("worker_closed")
        if isinstance(owner_ids, (str, bytes)):
            raise TypeError("owner_ids_must_be_an_iterable")
        if should_continue is not None and not callable(should_continue):
            raise TypeError("should_continue_must_be_callable")

        def check_continue() -> None:
            if should_continue is None:
                return
            try:
                allowed = should_continue()
            except Exception:
                raise RecurringAutomationWorkerError(
                    "maintenance_cancellation_check_failed",
                ) from None
            if allowed is not True:
                raise RecurringAutomationWorkerError("maintenance_cancelled")

        results: list[RecurringOwnerBatch] = []
        seen: set[str] = set()
        inspected = 0
        for raw_owner in owner_ids:
            check_continue()
            inspected += 1
            if inspected > self._max_owners * 10:
                raise RecurringAutomationWorkerError("owner_input_scan_limit_exceeded")
            if (not isinstance(raw_owner, str) or not raw_owner.strip()
                    or len(raw_owner) > 256
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_owner)):
                raise ValueError("owner_identifier_invalid")
            owner_id = raw_owner.strip()
            if owner_id in seen:
                continue
            if len(seen) >= self._max_owners:
                raise RecurringAutomationWorkerError("owner_batch_limit_exceeded")
            seen.add(owner_id)
            def require_owner_authorization() -> None:
                try:
                    authorized = self._authorize(owner_id)
                except Exception:
                    raise RecurringAutomationWorkerError(
                        "owner_authorization_failed",
                    ) from None
                if authorized is not True:
                    raise RecurringAutomationWorkerError("owner_not_authorized")

            require_owner_authorization()
            check_continue()
            materialized = self._store.materialize_due(
                owner_id=owner_id,
                max_schedules=self._max_schedules,
                max_catch_up=self._max_catch_up,
            )
            check_continue()
            # Owner/session authority may be revoked while materialization runs.
            # Revalidate immediately before crossing into the workflow outbox.
            require_owner_authorization()
            check_continue()
            dispatch_results = self._dispatcher.run_once(
                owner_id=owner_id,
                limit=self._dispatch_limit,
                before_dispatch=lambda: (
                    require_owner_authorization(),
                    check_continue(),
                ),
            )
            results.append(RecurringOwnerBatch(
                owner_id=owner_id,
                materialized_count=len(materialized),
                dispatch_results=tuple(dispatch_results),
            ))
        return tuple(results)

    def close(self) -> None:
        """Prevent further explicit runs; the host owns all external resources."""
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed


__all__ = [
    "RecurringAutomationWorker",
    "RecurringAutomationWorkerError",
    "RecurringOwnerBatch",
]
