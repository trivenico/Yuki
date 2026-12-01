"""Explicit lifecycle supervisor for registered specialist workers.

Importing this module starts no threads. The host service must invoke
run_until_shutdown() from its chosen process/thread lifecycle.
"""
from __future__ import annotations

from datetime import datetime, timezone
from threading import Event, Lock
import sys
from time import monotonic
from typing import Callable, Iterable

from automation.registered_specialist_worker import RegisteredSpecialistWorker


class SpecialistWorkerSupervisor:
    """Own a bounded set of registered workers and coordinate graceful shutdown."""

    def __init__(
        self,
        workers: Iterable[RegisteredSpecialistWorker],
        *,
        idle_sleep_seconds: float = 0.25,
        recovery_callback: Callable[[], object] | None = None,
        recovery_interval_seconds: float = 15.0,
        coordinator: object | None = None,
    ):
        items = tuple(workers)
        if not 1 <= len(items) <= 64:
            raise ValueError("supervisor requires between 1 and 64 workers.")
        if any(not isinstance(item, RegisteredSpecialistWorker) for item in items):
            raise TypeError("all supervised workers must be RegisteredSpecialistWorker instances.")
        ids = [item.worker.worker_id for item in items]
        if len(set(ids)) != len(ids):
            raise ValueError("supervised worker IDs must be unique.")
        if (
            isinstance(idle_sleep_seconds, bool)
            or not isinstance(idle_sleep_seconds, (int, float))
            or not 0.01 <= idle_sleep_seconds <= 30
        ):
            raise ValueError("idle_sleep_seconds must be between 0.01 and 30 seconds.")
        if recovery_callback is not None and not callable(recovery_callback):
            raise TypeError("recovery_callback must be callable.")
        if (
            isinstance(recovery_interval_seconds, bool)
            or not isinstance(recovery_interval_seconds, (int, float))
            or not 0.1 <= recovery_interval_seconds <= 3600
        ):
            raise ValueError("recovery_interval_seconds must be between 0.1 and 3600 seconds.")
        self.workers = items
        self.idle_sleep_seconds = float(idle_sleep_seconds)
        self.recovery_callback = recovery_callback
        # Optional explicit composition reference lets the packaged service
        # preflight validate coordinator/worker runtime identity.
        self.coordinator = coordinator
        self.recovery_interval_seconds = float(recovery_interval_seconds)
        self._last_recovery_at: float | None = None
        self._last_recovery_count = 0
        self._recovery_attempt_count = 0
        self._last_recovery_attempt_at: str | None = None
        self._last_recovery_succeeded_at: str | None = None
        self._recovery_state = "disabled" if recovery_callback is None else "idle"
        self._last_recovery_error: str | None = None
        self._shutdown = Event()
        self._lock = Lock()
        self._shutdown_lock = Lock()
        self._running = False
        self._closed = False
        self._shutdown_sessions_fenced = False

    @property
    def last_recovery_count(self) -> int:
        return self._last_recovery_count

    def _run_recovery_if_due(self) -> None:
        if self.recovery_callback is None:
            return
        now = monotonic()
        if (
            self._last_recovery_at is not None
            and now - self._last_recovery_at < self.recovery_interval_seconds
        ):
            return
        # Serialize the recovery-start decision with shutdown requests. If
        # shutdown wins this lock, no new recovery callback may begin.
        with self._lock:
            if self._shutdown.is_set() or self._closed:
                return
            # The callback must be a pre-authorized TaskRuntime.recover_expired
            # invocation. It interrupts only expired leases; it never requeues work.
            self._recovery_attempt_count += 1
            self._last_recovery_attempt_at = datetime.now(timezone.utc).isoformat()
            self._recovery_state = "running"
            self._last_recovery_error = None
        try:
            recovered = self.recovery_callback()
            if not isinstance(recovered, (list, tuple)):
                raise TypeError(
                    "recovery_callback must return a list or tuple of recovered tasks."
                )
        except Exception as exc:
            with self._lock:
                self._recovery_state = "failed"
                self._last_recovery_error = type(exc).__name__
            raise
        with self._lock:
            self._last_recovery_count = len(recovered)
            self._last_recovery_at = monotonic()
            self._last_recovery_succeeded_at = datetime.now(timezone.utc).isoformat()
            self._recovery_state = "succeeded"
            self._last_recovery_error = None

    def request_shutdown(self) -> None:
        """Fence sessions immediately so active sandboxes observe cancellation.

        Python handlers cannot be forcibly stopped safely. Their late results are
        rejected by durable task-lease/session checks after this fence.
        """
        # Share the recovery-start lock so shutdown and new recovery
        # attempts have a single, observable ordering.
        with self._lock:
            self._shutdown.set()
        # Serialize concurrent shutdown callers. A second caller must not
        # return while the first is still fencing other worker sessions.
        with self._shutdown_lock:
            with self._lock:
                if self._shutdown_sessions_fenced:
                    return
            errors = []
            for worker in reversed(self.workers):
                try:
                    worker.close()
                except Exception:
                    errors.append("worker_shutdown_failed")
            if errors:
                # Leave the fence incomplete so a later caller can retry every
                # idempotent close, including workers whose first close failed.
                raise RuntimeError("one or more worker sessions could not be fenced for shutdown.")
            with self._lock:
                self._shutdown_sessions_fenced = True

    def run_until_shutdown(self) -> None:
        """Register workers, drain approved work, and close sessions on exit."""
        with self._lock:
            if self._closed:
                raise RuntimeError("worker supervisor is closed.")
            if self._running:
                raise RuntimeError("worker supervisor is already running.")
            self._running = True
        try:
            for worker in self.workers:
                if self._shutdown.is_set():
                    break
                worker.start()
            while not self._shutdown.is_set():
                self._run_recovery_if_due()
                if self._shutdown.is_set():
                    break
                did_work = False
                for worker in self.workers:
                    if self._shutdown.is_set():
                        break
                    if worker.run_once() is not None:
                        did_work = True
                if not did_work and not self._shutdown.wait(self.idle_sleep_seconds):
                    continue
        finally:
            # Preserve an in-flight startup/worker exception if cleanup also
            # fails; replacing it with a generic shutdown error hides the
            # operational failure that caused the supervisor to exit.
            active_error = sys.exc_info()[1]
            errors = []
            # Close every configured adapter, not only workers recorded in
            # the local started list. A failure/interrupt can occur after an
            # adapter has persisted its registration but before startup bookkeeping.
            for worker in reversed(self.workers):
                try:
                    worker.close()
                except Exception:
                    errors.append("worker_shutdown_failed")
            with self._lock:
                self._running = False
                self._closed = True
            if errors:
                cleanup_error = RuntimeError(
                    "one or more supervised workers failed to shut down."
                )
                if active_error is not None:
                    add_note = getattr(active_error, "add_note", None)
                    if callable(add_note):
                        add_note(str(cleanup_error))
                    else:
                        active_error.__context__ = cleanup_error
                else:
                    raise cleanup_error

    def health_snapshot(self) -> dict[str, object]:
        """Return aggregate lifecycle and per-worker health without hiding partial shutdown."""
        worker_health = tuple(worker.health_snapshot() for worker in self.workers)
        shutdown_pending = sum(
            1 for item in worker_health if item.get("shutdown_pending")
        )
        registered = sum(1 for item in worker_health if item.get("registered"))
        heartbeat_alive = sum(
            1 for item in worker_health if item.get("heartbeat_thread_alive")
        )
        heartbeat_in_progress = sum(
            1 for item in worker_health if item.get("heartbeat_in_progress")
        )
        registry_errors = sum(
            1 for item in worker_health if item.get("registry_error") is not None
        )
        with self._lock:
            running = self._running
            closed = self._closed
            shutdown_requested = self._shutdown.is_set()
            recovery_state = self._recovery_state
            last_recovery_error = self._last_recovery_error
            last_recovery_count = self._last_recovery_count
            recovery_attempt_count = self._recovery_attempt_count
            last_recovery_attempt_at = self._last_recovery_attempt_at
            last_recovery_succeeded_at = self._last_recovery_succeeded_at
        if shutdown_pending:
            lifecycle_state = "shutdown_pending"
        elif closed:
            lifecycle_state = "closed"
        elif shutdown_requested:
            lifecycle_state = "shutdown_requested"
        elif running:
            lifecycle_state = "running"
        else:
            lifecycle_state = "not_started"

        fatal_worker_health = any(
            item.get("registry_error") == "worker_session_lost"
            or (
                item.get("registered")
                and not item.get("heartbeat_thread_alive")
            )
            for item in worker_health
        )
        if fatal_worker_health:
            health_state = "unhealthy"
        elif shutdown_pending or registry_errors or recovery_state == "failed":
            health_state = "degraded"
        elif shutdown_requested:
            health_state = "shutting_down"
        elif closed:
            health_state = "stopped"
        elif not running:
            health_state = "not_started"
        elif registered < len(worker_health):
            health_state = "starting"
        else:
            health_state = "healthy"

        return {
            "lifecycle_state": lifecycle_state,
            "health_state": health_state,
            "running": running,
            "shutdown_requested": shutdown_requested,
            "closed": closed,
            "worker_count": len(worker_health),
            "registered_worker_count": registered,
            "shutdown_pending_worker_count": shutdown_pending,
            "heartbeat_thread_alive_count": heartbeat_alive,
            "heartbeat_in_progress_count": heartbeat_in_progress,
            "registry_error_worker_count": registry_errors,
            "workers": worker_health,
            "recovery_state": recovery_state,
            "last_recovery_error": last_recovery_error,
            "last_recovery_count": last_recovery_count,
            "recovery_interval_seconds": self.recovery_interval_seconds,
            "recovery_attempt_count": recovery_attempt_count,
            "last_recovery_attempt_at": last_recovery_attempt_at,
            "last_recovery_succeeded_at": last_recovery_succeeded_at,
        }

    def close(self) -> None:
        """Fence worker sessions; the run-loop owner must join its own thread.

        When called during run_until_shutdown(), this method does not wait for
        an in-flight handler or the loop's final cleanup. The caller that owns
        the run-loop thread must join it before treating supervisor termination
        as complete.
        """
        self.request_shutdown()
        with self._lock:
            if self._running:
                return
            # Repeated close() calls retry workers whose earlier heartbeat join
            # timed out; worker adapters remain fenced while cleanup is pending.
            self._closed = True
        errors = []
        for worker in reversed(self.workers):
            try:
                worker.close()
            except Exception:
                errors.append("worker_shutdown_failed")
        if errors:
            raise RuntimeError("one or more supervised workers failed to shut down.")
