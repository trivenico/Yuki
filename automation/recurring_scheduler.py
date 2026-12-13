"""Supervised, bounded polling loop for recurring workflow dispatch.

The host process owns the thread/process lifecycle and supplies a stop event.
This module never starts background work during import or construction.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Any, Callable

from automation.recurring_dispatcher import RecurringTaskDispatcher


@dataclass(frozen=True)
class SchedulerCycle:
    started_at: str
    finished_at: str
    claimed: int
    dispatched: int
    retryable_failures: int


@dataclass(frozen=True)
class SchedulerHealth:
    status: str
    worker_id: str
    cycles: int
    dispatched: int
    retryable_failures: int
    last_started_at: str | None
    last_finished_at: str | None
    last_success_at: str | None
    last_error_code: str | None


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class RecurringSchedulerWorker:
    """Run bounded dispatch cycles under an external supervisor.

    run_forever is synchronous: a service manager, application lifespan, or
    test owns the thread and provides a threading.Event-like stop signal.
    """

    def __init__(
        self,
        dispatcher: RecurringTaskDispatcher,
        *,
        worker_id: str,
        poll_interval_seconds: float = 5.0,
        lease_seconds: int = 60,
        batch_limit: int = 25,
    ) -> None:
        if not isinstance(dispatcher, RecurringTaskDispatcher):
            raise TypeError("dispatcher must be a RecurringTaskDispatcher.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if isinstance(poll_interval_seconds, bool) or not isinstance(poll_interval_seconds, (int, float)) or not 0.1 <= poll_interval_seconds <= 300:
            raise ValueError("poll_interval_seconds must be between 0.1 and 300.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        if type(batch_limit) is not int or not 1 <= batch_limit <= 100:
            raise ValueError("batch_limit must be an integer from 1 to 100.")
        self.dispatcher = dispatcher
        self.worker_id = worker_id.strip()
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.lease_seconds = lease_seconds
        self.batch_limit = batch_limit
        self._lock = threading.Lock()
        self._health = SchedulerHealth(
            status="idle", worker_id=self.worker_id, cycles=0, dispatched=0,
            retryable_failures=0, last_started_at=None, last_finished_at=None,
            last_success_at=None, last_error_code=None,
        )

    @property
    def health(self) -> SchedulerHealth:
        """Return an immutable, thread-safe health snapshot."""
        with self._lock:
            return self._health

    def run_once(self) -> SchedulerCycle:
        """Perform one bounded poll; exceptions propagate to the host supervisor."""
        started = _timestamp()
        with self._lock:
            previous = self._health
            self._health = SchedulerHealth(
                status="running", worker_id=self.worker_id,
                cycles=previous.cycles, dispatched=previous.dispatched,
                retryable_failures=previous.retryable_failures,
                last_started_at=started, last_finished_at=previous.last_finished_at,
                last_success_at=previous.last_success_at,
                last_error_code=previous.last_error_code,
            )
        try:
            results = self.dispatcher.run_once(
                worker_id=self.worker_id,
                lease_seconds=self.lease_seconds,
                limit=self.batch_limit,
            )
            finished = _timestamp()
            dispatched = sum(result.state == "dispatched" for result in results)
            failures = sum(result.state == "retryable_failure" for result in results)
            with self._lock:
                previous = self._health
                self._health = SchedulerHealth(
                    status="healthy" if failures == 0 else "degraded",
                    worker_id=self.worker_id, cycles=previous.cycles + 1,
                    dispatched=previous.dispatched + dispatched,
                    retryable_failures=previous.retryable_failures + failures,
                    last_started_at=started, last_finished_at=finished,
                    last_success_at=finished if failures == 0 else previous.last_success_at,
                    last_error_code=next((r.error_code for r in results if r.state == "retryable_failure"), None),
                )
            return SchedulerCycle(started, finished, len(results), dispatched, failures)
        except Exception as exc:
            finished = _timestamp()
            with self._lock:
                previous = self._health
                self._health = SchedulerHealth(
                    status="degraded", worker_id=self.worker_id,
                    cycles=previous.cycles + 1, dispatched=previous.dispatched,
                    retryable_failures=previous.retryable_failures + 1,
                    last_started_at=started, last_finished_at=finished,
                    last_success_at=previous.last_success_at,
                    last_error_code=type(exc).__name__,
                )
            raise

    def run_forever(self, stop_event: Any, on_health: Callable[[SchedulerHealth], None] | None = None) -> None:
        """Poll until stop is requested; waiting is interruptible and no thread is spawned."""
        if not callable(getattr(stop_event, "wait", None)) or not callable(getattr(stop_event, "is_set", None)):
            raise TypeError("stop_event must provide wait(timeout) and is_set().")
        if on_health is not None and not callable(on_health):
            raise TypeError("on_health must be callable when provided.")
        with self._lock:
            previous = self._health
            self._health = SchedulerHealth(
                status="starting", worker_id=self.worker_id,
                cycles=previous.cycles, dispatched=previous.dispatched,
                retryable_failures=previous.retryable_failures,
                last_started_at=previous.last_started_at,
                last_finished_at=previous.last_finished_at,
                last_success_at=previous.last_success_at,
                last_error_code=previous.last_error_code,
            )
        try:
            if on_health is not None:
                on_health(self.health)
            while not stop_event.is_set():
                try:
                    self.run_once()
                except Exception:
                    # Health records the exception class; the host can alert.
                    # Keep polling so transient storage errors can recover.
                    pass
                if on_health is not None:
                    on_health(self.health)
                if stop_event.wait(self.poll_interval_seconds):
                    break
        finally:
            with self._lock:
                previous = self._health
                self._health = SchedulerHealth(
                    status="stopped", worker_id=self.worker_id,
                    cycles=previous.cycles, dispatched=previous.dispatched,
                    retryable_failures=previous.retryable_failures,
                    last_started_at=previous.last_started_at,
                    last_finished_at=previous.last_finished_at,
                    last_success_at=previous.last_success_at,
                    last_error_code=previous.last_error_code,
                )
            if on_health is not None:
                on_health(self.health)
