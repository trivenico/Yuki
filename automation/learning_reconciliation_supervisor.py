"""Explicitly started host supervisor for bounded learning reconciliation.

No thread starts during construction or import. The embedding host must provide
an owner enumerator and an independent authorization callback.
"""
from __future__ import annotations

from threading import Event, Lock, Thread
from time import monotonic, time
from typing import Callable, Iterable, Any

from automation.learning_reconciliation import (
    LearningReconciliationWorker,
    LearningReconciliationWorkerError,
)


class LearningReconciliationSupervisorError(RuntimeError):
    """Supervisor lifecycle or shutdown failed."""


class LearningReconciliationSupervisor:
    """Own one opt-in background loop with bounded retries and health state."""

    def __init__(
        self,
        worker: LearningReconciliationWorker,
        *,
        owner_source: Callable[[], Iterable[str]],
        interval_seconds: float = 60.0,
        max_backoff_seconds: float = 900.0,
        batch_size: int = 100,
        thread_factory: Callable[..., Thread] = Thread,
    ) -> None:
        if not isinstance(worker, LearningReconciliationWorker):
            raise TypeError("learning_reconciliation_worker_required")
        if not callable(owner_source):
            raise TypeError("owner_source_must_be_callable")
        if isinstance(interval_seconds, bool) or not isinstance(interval_seconds, (int, float)) or not 1 <= interval_seconds <= 86400:
            raise ValueError("interval_seconds_out_of_range")
        if isinstance(max_backoff_seconds, bool) or not isinstance(max_backoff_seconds, (int, float)) or not interval_seconds <= max_backoff_seconds <= 604800:
            raise ValueError("max_backoff_seconds_out_of_range")
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError("batch_size_out_of_range")
        if not callable(thread_factory):
            raise TypeError("thread_factory_must_be_callable")
        self._worker = worker
        self._owner_source = owner_source
        self._interval = float(interval_seconds)
        self._max_backoff = float(max_backoff_seconds)
        self._batch_size = batch_size
        self._thread_factory = thread_factory
        self._lock = Lock()
        self._stop = Event()
        self._thread: Thread | None = None
        self._closed = False
        self._last_success_at: float | None = None
        self._last_failure_at: float | None = None
        self._last_error_code: str | None = None
        self._consecutive_failures = 0
        self._runs = 0
        self._totals = {"owners": 0, "scanned": 0, "recorded": 0, "skipped": 0}

    def start(self) -> None:
        """Start only when explicitly called by the trusted host."""
        with self._lock:
            if self._closed:
                raise LearningReconciliationSupervisorError("supervisor_closed")
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            thread = self._thread_factory(
                target=self._run,
                name="yuki-learning-reconciliation",
                daemon=False,
            )
            self._thread = thread
            try:
                thread.start()
            except Exception:
                self._thread = None
                raise

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                owners = self._owner_source()
                result = self._worker.run_once(owners, batch_size=self._batch_size)
                with self._lock:
                    self._runs += 1
                    self._last_success_at = time()
                    self._last_error_code = None
                    self._consecutive_failures = 0
                    for key in self._totals:
                        self._totals[key] += result[key]
                delay = self._interval
            except Exception as exc:
                with self._lock:
                    self._runs += 1
                    self._last_failure_at = time()
                    self._consecutive_failures += 1
                    # Store a stable category only; exception text may contain
                    # owner identifiers, SQL fragments, or sensitive context.
                    raw_code = (
                        exc.args[0] if isinstance(exc, LearningReconciliationWorkerError)
                        and exc.args and isinstance(exc.args[0], str)
                        else "reconciliation_run_failed"
                    )
                    self._last_error_code = raw_code.split(":", 1)[0][:80]
                    exponent = min(self._consecutive_failures - 1, 20)
                    delay = min(self._interval * (2 ** exponent), self._max_backoff)
            self._stop.wait(delay)

    def health(self) -> dict[str, Any]:
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
            return {
                "state": "closed" if self._closed else "running" if running else "stopped",
                "runs": self._runs,
                "consecutive_failures": self._consecutive_failures,
                "last_success_at": self._last_success_at,
                "last_failure_at": self._last_failure_at,
                "last_error_code": self._last_error_code,
                "totals": dict(self._totals),
            }

    def stop(self, *, timeout_seconds: float = 10.0) -> None:
        """Request cooperative stop; never close the worker under a live thread."""
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 <= timeout_seconds <= 300:
            raise ValueError("timeout_seconds_out_of_range")
        with self._lock:
            thread = self._thread
            if thread is None:
                self._closed = True
                self._worker.close()
                return
            self._stop.set()
        thread.join(float(timeout_seconds))
        if thread.is_alive():
            raise LearningReconciliationSupervisorError("shutdown_timeout_worker_still_running")
        with self._lock:
            self._closed = True
            self._worker.close()
            self._thread = None

    def close(self) -> None:
        self.stop()
