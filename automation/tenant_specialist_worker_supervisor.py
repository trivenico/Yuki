"""Tenant-aware lifecycle supervisor for owned specialist workers.

This supervisor deliberately does not wrap the legacy registered-worker adapter:
each worker remains bound to its own trusted TaskOwnerContext and
TenantWorkflowRunStore. It owns polling and shutdown only; task authorization,
leases, and recovery remain in the tenant runtime/store.
"""
from __future__ import annotations

from threading import Event, Lock
from time import monotonic
from typing import Iterable

from automation.tenant_specialist_worker import TenantSpecialistTaskWorker


class TenantSpecialistWorkerSupervisor:
    """Poll a bounded set of tenant-bound workers with graceful shutdown."""

    def __init__(
        self,
        workers: Iterable[TenantSpecialistTaskWorker],
        *,
        idle_sleep_seconds: float = 0.25,
    ) -> None:
        items = tuple(workers)
        if not 1 <= len(items) <= 64:
            raise ValueError("supervisor requires between 1 and 64 tenant workers.")
        if any(type(item) is not TenantSpecialistTaskWorker for item in items):
            raise TypeError("all workers must be TenantSpecialistTaskWorker instances.")
        worker_ids = [item.worker_id for item in items]
        if len(worker_ids) != len(set(worker_ids)):
            raise ValueError("tenant worker IDs must be unique within a supervisor.")
        if (
            isinstance(idle_sleep_seconds, bool)
            or not isinstance(idle_sleep_seconds, (int, float))
            or not 0.01 <= idle_sleep_seconds <= 30
        ):
            raise ValueError("idle_sleep_seconds must be between 0.01 and 30 seconds.")
        self.workers = items
        self.idle_sleep_seconds = float(idle_sleep_seconds)
        self._shutdown = Event()
        self._lock = Lock()
        self._running = False
        self._closed = False
        self._cycles = 0
        self._claimed = 0
        self._idle_cycles = 0
        self._worker_errors = 0
        self._last_error_type: str | None = None
        self._last_activity_at: float | None = None

    def request_shutdown(self) -> None:
        """Stop new claims; an in-flight synchronous handler is allowed to unwind."""
        self._shutdown.set()

    def run_until_shutdown(self) -> None:
        """Poll each worker once per cycle until shutdown is requested.

        Worker exceptions are isolated so one tenant's provider/storage failure
        does not stop unrelated workers. Failed polls are backed off to avoid
        a hot loop during persistent provider, authorization, or storage outages.
        The worker itself remains responsible for leaving uncertain leases
        untouched and for recording safe failures.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("tenant worker supervisor is closed.")
            if self._running:
                raise RuntimeError("tenant worker supervisor is already running.")
            self._running = True
        try:
            while not self._shutdown.is_set():
                did_work = False
                for worker in self.workers:
                    if self._shutdown.is_set():
                        break
                    try:
                        result = worker.run_once()
                    except Exception as exc:
                        with self._lock:
                            self._worker_errors += 1
                            self._last_error_type = type(exc).__name__
                        # Shutdown interrupts the backoff; never spin on a
                        # failing worker and consume a full CPU core.
                        self._shutdown.wait(self.idle_sleep_seconds)
                        continue
                    if result is not None:
                        did_work = True
                        with self._lock:
                            self._claimed += 1
                            self._last_activity_at = monotonic()
                with self._lock:
                    self._cycles += 1
                    if not did_work:
                        self._idle_cycles += 1
                if not did_work:
                    self._shutdown.wait(self.idle_sleep_seconds)
        finally:
            with self._lock:
                self._running = False

    def close(self) -> None:
        """Request shutdown and mark closed after the run loop has unwound."""
        self.request_shutdown()
        with self._lock:
            if self._running:
                raise RuntimeError("cannot close tenant supervisor while its run loop is active.")
            self._closed = True

    def health_snapshot(self) -> dict[str, object]:
        with self._lock:
            running = self._running
            closed = self._closed
            shutdown_requested = self._shutdown.is_set()
            cycles = self._cycles
            claimed = self._claimed
            idle_cycles = self._idle_cycles
            worker_errors = self._worker_errors
            last_error_type = self._last_error_type
            last_activity_at = self._last_activity_at
        state = (
            "closed" if closed else
            "shutdown_requested" if shutdown_requested else
            "running" if running else "not_started"
        )
        health = "degraded" if worker_errors else (
            "shutting_down" if shutdown_requested else
            "healthy" if running else
            "stopped" if closed else "not_started"
        )
        return {
            "lifecycle_state": state,
            "health_state": health,
            "running": running,
            "closed": closed,
            "shutdown_requested": shutdown_requested,
            "worker_count": len(self.workers),
            "cycle_count": cycles,
            "claimed_task_count": claimed,
            "idle_cycle_count": idle_cycles,
            "worker_error_count": worker_errors,
            "last_error_type": last_error_type,
            "last_activity_monotonic": last_activity_at,
        }
