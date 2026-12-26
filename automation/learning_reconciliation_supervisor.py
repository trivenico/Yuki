"""Explicitly started host supervisor for bounded learning reconciliation.

No thread starts during construction or import. The embedding host supplies
trusted owner enumeration and the worker enforces a second owner authorization.
"""
from __future__ import annotations

from threading import Event, Lock, Thread
from time import time
from typing import Any, Callable, Iterable

from automation.maintenance_lease import MaintenanceLease, SQLiteMaintenanceLeaseStore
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
        interval_seconds: float = 300.0,
        max_backoff_seconds: float = 3600.0,
        batch_size: int = 100,
        thread_factory: Callable[..., Thread] = Thread,
        lease_store: SQLiteMaintenanceLeaseStore | None = None,
        lease_name: str = "learning-reconciliation",
        holder_id: str | None = None,
        lease_ttl_seconds: float = 900.0,
    ) -> None:
        if not isinstance(worker, LearningReconciliationWorker):
            raise TypeError("learning_reconciliation_worker_required")
        if not callable(owner_source):
            raise TypeError("owner_source_must_be_callable")
        if (isinstance(interval_seconds, bool)
                or type(interval_seconds) not in (int, float)
                or not 1 <= interval_seconds <= 86400):
            raise ValueError("interval_seconds_out_of_range")
        if (isinstance(max_backoff_seconds, bool)
                or type(max_backoff_seconds) not in (int, float)
                or not interval_seconds <= max_backoff_seconds <= 604800):
            raise ValueError("max_backoff_seconds_out_of_range")
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError("batch_size_out_of_range")
        if not callable(thread_factory):
            raise TypeError("thread_factory_must_be_callable")
        if (lease_store is not None
                and not isinstance(lease_store, SQLiteMaintenanceLeaseStore)):
            raise TypeError("lease_store_must_be_sqlite_maintenance_lease_store")
        if (not isinstance(lease_name, str) or not lease_name.strip()
                or len(lease_name) > 120 or "\x00" in lease_name):
            raise ValueError("lease_name_invalid")
        if lease_store is not None and holder_id is None:
            holder_id = lease_store.new_holder_id()
        if lease_store is not None and (
            not isinstance(holder_id, str) or not holder_id
        ):
            raise ValueError("lease_holder_required")
        if (isinstance(lease_ttl_seconds, bool)
                or type(lease_ttl_seconds) not in (int, float)
                or not 5 <= lease_ttl_seconds <= 86400):
            raise ValueError("lease_ttl_out_of_range")
        self._lease_store = lease_store
        self._lease_name = lease_name
        self._holder_id = holder_id
        self._lease_ttl = float(lease_ttl_seconds)
        self._lease: MaintenanceLease | None = None
        self._lease_contentions = 0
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

    def _acquire_or_renew_lease(self) -> bool:
        if self._lease_store is None:
            return True
        with self._lock:
            lease = self._lease
        if lease is None:
            renewed = self._lease_store.try_acquire(
                self._lease_name, self._holder_id,
                ttl_seconds=self._lease_ttl,
            )
        else:
            renewed = self._lease_store.renew(
                lease, ttl_seconds=self._lease_ttl,
            )
        with self._lock:
            self._lease = renewed
            if renewed is None:
                self._lease_contentions += 1
                self._last_error_code = "maintenance_lease_unavailable"
        return renewed is not None

    def _run_batch_with_heartbeat(self) -> dict[str, Any]:
        if self._lease_store is None:
            return self._worker.run_once(
                self._owner_source(), batch_size=self._batch_size,
            )

        heartbeat_stop = Event()
        lease_lost = Event()
        heartbeat_interval = max(0.5, min(self._lease_ttl / 3.0, 30.0))

        def heartbeat() -> None:
            while not heartbeat_stop.wait(heartbeat_interval):
                with self._lock:
                    current = self._lease
                if current is None:
                    lease_lost.set()
                    return
                try:
                    renewed = self._lease_store.renew(
                        current, ttl_seconds=self._lease_ttl,
                    )
                except Exception:
                    lease_lost.set()
                    return
                if renewed is None:
                    lease_lost.set()
                    return
                with self._lock:
                    if self._lease == current:
                        self._lease = renewed
                    else:
                        # A changed lease identity is never silently adopted.
                        lease_lost.set()
                        return

        heartbeat_thread = Thread(
            target=heartbeat,
            name="yuki-learning-lease-heartbeat",
            daemon=True,
        )
        heartbeat_thread.start()

        def should_continue() -> bool:
            if self._stop.is_set() or lease_lost.is_set():
                return False
            with self._lock:
                current = self._lease
            if current is None:
                lease_lost.set()
                return False
            try:
                current_valid = self._lease_store.is_current(current)
            except Exception:
                current_valid = False
            if not current_valid:
                lease_lost.set()
                return False
            return not self._stop.is_set() and not lease_lost.is_set()

        result = None
        worker_error: Exception | None = None
        try:
            owners = self._owner_source()
            result = self._worker.run_once(
                owners,
                batch_size=self._batch_size,
                should_continue=should_continue,
            )
        except Exception as exc:
            # Defer propagation until after the lease is checked and any stale
            # local handle is cleared. Otherwise cancellation can strand an
            # expired generation in memory and delay safe reacquisition.
            worker_error = exc
        finally:
            heartbeat_stop.set()
            heartbeat_thread.join(timeout=max(1.0, heartbeat_interval + 1.0))
            if heartbeat_thread.is_alive():
                lease_lost.set()

        with self._lock:
            final_lease = self._lease
        try:
            lease_valid = (
                final_lease is not None
                and self._lease_store.is_current(final_lease)
            )
        except Exception:
            lease_valid = False
        if lease_lost.is_set() or not lease_valid:
            with self._lock:
                if self._lease == final_lease:
                    # A stale generation must never be renewed again. Clear
                    # only our local handle; a later loop may safely contend
                    # for a fresh lease after the current holder releases it.
                    self._lease = None
            raise LearningReconciliationWorkerError("maintenance_lease_lost")
        if self._stop.is_set():
            raise LearningReconciliationWorkerError("reconciliation_cancelled")
        if worker_error is not None:
            raise worker_error
        if not isinstance(result, dict):
            raise LearningReconciliationWorkerError("reconciliation_result_invalid")
        return result

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if not self._acquire_or_renew_lease():
                    self._stop.wait(self._interval)
                    continue
                result = self._run_batch_with_heartbeat()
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
                "lease_enabled": self._lease_store is not None,
                "lease_contentions": self._lease_contentions,
                "lease_generation": self._lease.generation if self._lease is not None else None,
            }

    def stop(self, *, timeout_seconds: float = 10.0) -> None:
        """Request cooperative stop; retain lease identity if release needs retry."""
        if (isinstance(timeout_seconds, bool)
                or type(timeout_seconds) not in (int, float)
                or not 0 <= timeout_seconds <= 300):
            raise ValueError("shutdown_timeout_out_of_range")
        with self._lock:
            thread = self._thread
            self._stop.set()
        if thread is not None:
            thread.join(float(timeout_seconds))
            if thread.is_alive():
                raise LearningReconciliationSupervisorError(
                    "shutdown_timeout_worker_still_running",
                )
        with self._lock:
            self._closed = True
            self._worker.close()
            self._thread = None
            lease = self._lease
        if lease is not None and self._lease_store is not None:
            self._lease_store.release(lease)
            with self._lock:
                if self._lease == lease:
                    self._lease = None

    def close(self) -> None:
        self.stop()
