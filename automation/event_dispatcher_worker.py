"""Supervised bounded polling worker for durable event inbox dispatch."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Any, Callable

from automation.event_inbox import EventInboxStore
from automation.workflow_store import WorkflowRunStore


@dataclass(frozen=True)
class EventDispatcherHealth:
    status: str
    worker_id: str
    cycles: int
    dispatched: int
    retryable_failures: int
    last_started_at: str | None
    last_finished_at: str | None
    last_success_at: str | None
    last_error_code: str | None


@dataclass(frozen=True)
class EventDispatcherCycle:
    started_at: str
    finished_at: str
    claimed: int
    dispatched: int
    retryable_failures: int


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class EventDispatcherWorker:
    """Synchronous worker; an external supervisor owns process/thread lifecycle."""

    def __init__(
        self, inbox: EventInboxStore, workflow_store: WorkflowRunStore, *,
        worker_id: str, poll_interval_seconds: float = 5.0,
        lease_seconds: int = 60, batch_limit: int = 25,
        owner_id: str | None = None,
    ) -> None:
        if not isinstance(inbox, EventInboxStore):
            raise TypeError("inbox must be an EventInboxStore.")
        if not isinstance(workflow_store, WorkflowRunStore):
            raise TypeError("workflow_store must be a WorkflowRunStore.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if isinstance(poll_interval_seconds, bool) or not isinstance(poll_interval_seconds, (int, float)) or not 0.1 <= poll_interval_seconds <= 300:
            raise ValueError("poll_interval_seconds must be between 0.1 and 300.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        if type(batch_limit) is not int or not 1 <= batch_limit <= 100:
            raise ValueError("batch_limit must be an integer from 1 to 100.")
        if owner_id is not None and (
            not isinstance(owner_id, str) or not owner_id.strip()
            or len(owner_id) > 200 or "\\x00" in owner_id
        ):
            raise ValueError("owner_id must be non-empty bounded text.")
        self.inbox = inbox
        self.workflow_store = workflow_store
        self.worker_id = worker_id.strip()
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.lease_seconds = lease_seconds
        self.batch_limit = batch_limit
        self.owner_id = owner_id.strip() if owner_id is not None else None
        self._lock = threading.Lock()
        self._health = EventDispatcherHealth(
            "idle", self.worker_id, 0, 0, 0, None, None, None, None,
        )

    @property
    def health(self) -> EventDispatcherHealth:
        with self._lock:
            return self._health

    def run_once(self) -> EventDispatcherCycle:
        started = _timestamp()
        with self._lock:
            previous = self._health
            self._health = EventDispatcherHealth(
                "running", self.worker_id, previous.cycles, previous.dispatched,
                previous.retryable_failures, started, previous.last_finished_at,
                previous.last_success_at, previous.last_error_code,
            )
        try:
            results = self.inbox.dispatch_pending(
                self.workflow_store, worker_id=self.worker_id,
                limit=self.batch_limit, lease_seconds=self.lease_seconds,
                owner_id=self.owner_id,
            )
            finished = _timestamp()
            dispatched = sum(item["state"] == "dispatched" for item in results)
            failures = sum(item["state"] != "dispatched" for item in results)
            with self._lock:
                previous = self._health
                self._health = EventDispatcherHealth(
                    "healthy" if failures == 0 else "degraded", self.worker_id,
                    previous.cycles + 1, previous.dispatched + dispatched,
                    previous.retryable_failures + failures, started, finished,
                    finished if failures == 0 else previous.last_success_at,
                    "dispatch_not_acknowledged" if failures else None,
                )
            return EventDispatcherCycle(started, finished, len(results), dispatched, failures)
        except Exception as exc:
            finished = _timestamp()
            with self._lock:
                previous = self._health
                self._health = EventDispatcherHealth(
                    "degraded", self.worker_id, previous.cycles + 1,
                    previous.dispatched, previous.retryable_failures + 1,
                    started, finished, previous.last_success_at, type(exc).__name__,
                )
            raise

    def run_forever(
        self, stop_event: Any,
        on_health: Callable[[EventDispatcherHealth], None] | None = None,
    ) -> None:
        if not callable(getattr(stop_event, "wait", None)) or not callable(getattr(stop_event, "is_set", None)):
            raise TypeError("stop_event must provide wait(timeout) and is_set().")
        if on_health is not None and not callable(on_health):
            raise TypeError("on_health must be callable when provided.")
        with self._lock:
            previous = self._health
            self._health = EventDispatcherHealth(
                "starting", self.worker_id, previous.cycles, previous.dispatched,
                previous.retryable_failures, previous.last_started_at,
                previous.last_finished_at, previous.last_success_at, previous.last_error_code,
            )
        try:
            if on_health is not None:
                on_health(self.health)
            while not stop_event.is_set():
                try:
                    self.run_once()
                except Exception:
                    # Health captures the exception class; keep polling for recovery.
                    pass
                if on_health is not None:
                    on_health(self.health)
                if stop_event.wait(self.poll_interval_seconds):
                    break
        finally:
            with self._lock:
                previous = self._health
                self._health = EventDispatcherHealth(
                    "stopped", self.worker_id, previous.cycles, previous.dispatched,
                    previous.retryable_failures, previous.last_started_at,
                    previous.last_finished_at, previous.last_success_at, previous.last_error_code,
                )
            if on_health is not None:
                on_health(self.health)
