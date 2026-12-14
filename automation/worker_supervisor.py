"""Explicit lifecycle supervisor for bounded specialist task workers.

The service owns no implicit thread or process. A deployment supervisor invokes
run_forever() in its managed process and signals stop_event during shutdown.
An in-flight provider call is not forcibly interrupted; lease heartbeat remains
active until the handler returns.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import threading
from threading import get_ident
import time
from typing import Callable

from automation.specialist_worker import SpecialistTaskWorker
from automation.task_runtime import TaskRuntime
from automation.agent_health import AgentHealthStore


@dataclass(frozen=True)
class WorkerCycleReport:
    recovered_task_ids: tuple[str, ...]
    processed_count: int
    succeeded_count: int
    failed_count: int
    idle: bool


@dataclass(frozen=True)
class WorkerServiceHealth:
    status: str
    cycles: int
    recovered_tasks: int
    processed_tasks: int
    succeeded_tasks: int
    failed_tasks: int
    consecutive_errors: int
    last_cycle_at: str | None
    last_error_code: str | None
    stopped_reason: str | None


class WorkerSupervisor:
    """Run bounded recovery/execution cycles with an explicit process lifecycle."""

    def __init__(
        self, runtime: TaskRuntime, worker: SpecialistTaskWorker, *,
        max_tasks_per_cycle: int = 10, recovery_limit: int = 50, max_workers: int = 1,
        agent_health_store: AgentHealthStore | None = None,
        recovery_owner_id: str | None = None,
    ) -> None:
        if not isinstance(runtime, TaskRuntime):
            raise TypeError("runtime must be a TaskRuntime.")
        if not isinstance(worker, SpecialistTaskWorker):
            raise TypeError("worker must be a SpecialistTaskWorker.")
        if worker.runtime is not runtime:
            raise ValueError("worker and supervisor must share the same TaskRuntime instance.")
        if type(max_tasks_per_cycle) is not int or not 1 <= max_tasks_per_cycle <= 100:
            raise ValueError("max_tasks_per_cycle must be an integer from 1 to 100.")
        if type(recovery_limit) is not int or not 1 <= recovery_limit <= 100:
            raise ValueError("recovery_limit must be an integer from 1 to 100.")
        if type(max_workers) is not int or not 1 <= max_workers <= 16:
            raise ValueError("max_workers must be an integer from 1 to 16.")
        if agent_health_store is not None and not isinstance(agent_health_store, AgentHealthStore):
            raise TypeError("agent_health_store must be an AgentHealthStore.")
        if recovery_owner_id is not None and (
            not isinstance(recovery_owner_id, str) or not recovery_owner_id.strip()
            or len(recovery_owner_id) > 200 or "\x00" in recovery_owner_id
        ):
            raise ValueError("recovery_owner_id must be bounded non-empty text.")
        if worker.owner_id_provider is not None and recovery_owner_id is not None:
            raise ValueError("dynamic worker ownership cannot use a static recovery owner.")
        if worker.claim_owner_id is not None and recovery_owner_id != worker.claim_owner_id:
            raise ValueError("worker claim owner and recovery owner must match.")
        self.recovery_owner_id = recovery_owner_id.strip() if recovery_owner_id is not None else None
        self.runtime, self.worker = runtime, worker
        self.agent_health_store = agent_health_store
        self.max_tasks_per_cycle = max_tasks_per_cycle
        self.recovery_limit = recovery_limit
        self.max_workers = max_workers
        self._cycle_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._shutdown_event = threading.Event()
        self._cycle_thread_id: int | None = None
        self._closing = False
        self._closed = False

    @property
    def closed(self) -> bool:
        """Whether all supervisor cycles have drained and shutdown completed."""
        with self._state_lock:
            return self._closed

    @property
    def closing(self) -> bool:
        """Whether shutdown has fenced new cycles and is draining active work."""
        with self._state_lock:
            return self._closing

    def close(self) -> None:
        """Fence new cycles and wait for any active cycle to drain.

        This does not cancel a provider call. It blocks until the current bounded
        cycle returns, ensuring the provider can be released safely afterwards.
        """
        # A handler must never synchronously close its own supervisor: that
        # would wait forever for the cycle lock it currently owns.
        with self._state_lock:
            if self._cycle_thread_id == get_ident():
                raise RuntimeError("worker supervisor cannot be closed from its active cycle.")
            if self._closed:
                return
            self._closing = True
            self._shutdown_event.set()
        with self._cycle_lock:
            with self._state_lock:
                self._closed = True

    def run_cycle(self, *, stop_event=None) -> WorkerCycleReport:
        """Run one bounded cycle; reject overlapping user-triggered executions.

        An optional stop event prevents new claims during graceful shutdown. Work
        already claimed is allowed to finish under its lease and ownership checks.
        """
        # Reserve the cycle atomically against close(): once shutdown marks
        # _closing, no new cycle may slip in while close waits for the active one.
        with self._state_lock:
            if self._closing or self._closed:
                raise RuntimeError("worker supervisor is closed.")
            if not self._cycle_lock.acquire(blocking=False):
                raise RuntimeError("a worker cycle is already running.")
            self._cycle_thread_id = get_ident()
        try:
            return self._run_cycle(stop_event=stop_event)
        finally:
            with self._state_lock:
                self._cycle_thread_id = None
            self._cycle_lock.release()

    def _run_cycle(self, *, stop_event=None) -> WorkerCycleReport:
        """Recover expired leases and process work for one authenticated owner."""
        if stop_event is not None and not callable(getattr(stop_event, "is_set", None)):
            raise TypeError("stop_event must provide is_set().")
        owner_id = self.recovery_owner_id
        if self.worker.owner_id_provider is not None:
            owner_id = self.worker._current_claim_owner()
            if owner_id is None:
                return WorkerCycleReport(
                    recovered_task_ids=(), processed_count=0,
                    succeeded_count=0, failed_count=0, idle=True,
                )
        recovered = self.runtime.recover_expired(
            actor_id=self.worker.service_actor_id, limit=self.recovery_limit,
            owner_id=owner_id,
        )
        if self.max_workers == 1:
            results = []
            for _ in range(self.max_tasks_per_cycle):
                if stop_event is not None and stop_event.is_set():
                    break
                result = self.worker.run_once()
                if result is None:
                    break
                results.append(result)
        else:
            results = list(self.worker.run_concurrently(
                max_workers=self.max_workers, max_tasks=self.max_tasks_per_cycle,
                stop_event=stop_event,
            ))
        processed = len(results)
        succeeded = sum(result.state == "succeeded" for result in results)
        failed = sum(result.state == "failed" for result in results)
        return WorkerCycleReport(
            recovered_task_ids=tuple(record.task_id for record in recovered),
            processed_count=processed, succeeded_count=succeeded,
            failed_count=failed, idle=processed < self.max_tasks_per_cycle,
        )

    def run_forever(
        self, *, stop_event=None, idle_interval_seconds: float = 1.0,
        error_backoff_initial_seconds: float = 0.5,
        error_backoff_max_seconds: float = 30.0,
        max_consecutive_errors: int = 8,
        wait: Callable[[float], object] | None = None,
        on_health: Callable[[WorkerServiceHealth], object] | None = None,
    ) -> WorkerServiceHealth:
        """Run until stopped or the bounded consecutive-error threshold is reached.

        Stop is observed between cycles and during idle/backoff waits. It cannot
        cancel an in-flight handler; the handler's lease heartbeat remains active
        until it exits, after which normal ownership checks run. Error text is
        never exposed in health snapshots.
        """
        for name, value, low, high in (
            ("idle_interval_seconds", idle_interval_seconds, 0.05, 300.0),
            ("error_backoff_initial_seconds", error_backoff_initial_seconds, 0.05, 60.0),
            ("error_backoff_max_seconds", error_backoff_max_seconds, 0.05, 300.0),
        ):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not low <= value <= high):
                raise ValueError(name + " is outside its supported bounds.")
        if error_backoff_max_seconds < error_backoff_initial_seconds:
            raise ValueError("error backoff maximum must be at least its initial value.")
        if type(max_consecutive_errors) is not int or not 1 <= max_consecutive_errors <= 100:
            raise ValueError("max_consecutive_errors must be an integer from 1 to 100.")

        stop = stop_event if stop_event is not None else threading.Event()
        if not callable(getattr(stop, "is_set", None)):
            raise TypeError("stop_event must provide is_set().")
        if wait is None:
            # Wake promptly for either the caller's stop event or close().
            # Polling the caller event in short bounded intervals avoids a
            # second thread/registration mechanism while the private event
            # gives close() an immediate wake-up path.
            def wait_fn(seconds: float) -> None:
                deadline = time.monotonic() + max(0.0, seconds)
                while not stop.is_set() and not self._shutdown_event.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    self._shutdown_event.wait(min(remaining, 0.1))
        else:
            wait_fn = wait
        if not callable(wait_fn):
            raise TypeError("wait must be callable.")
        if on_health is not None and not callable(on_health):
            raise TypeError("on_health must be callable.")

        cycles = recovered = processed = succeeded = failed = consecutive = 0
        last_cycle_at = last_error_code = stopped_reason = None
        status = "starting"

        def snapshot() -> WorkerServiceHealth:
            return WorkerServiceHealth(
                status=status, cycles=cycles, recovered_tasks=recovered,
                processed_tasks=processed, succeeded_tasks=succeeded,
                failed_tasks=failed, consecutive_errors=consecutive,
                last_cycle_at=last_cycle_at, last_error_code=last_error_code,
                stopped_reason=stopped_reason,
            )

        def publish() -> None:
            if self.agent_health_store is not None:
                try:
                    self.agent_health_store.heartbeat(
                        worker_id=self.worker.worker_id,
                        agent_ids=self.worker.handlers.keys(), status=status,
                        last_error_code=last_error_code if status == "degraded" else None,
                    )
                except Exception:
                    # Telemetry persistence must never prevent task processing.
                    pass
            if on_health is not None:
                on_health(snapshot())

        status = "running"
        publish()
        while not stop.is_set() and not self.closing and not self.closed:
            try:
                report = self.run_cycle(stop_event=stop)
                cycles += 1
                recovered += len(report.recovered_task_ids)
                processed += report.processed_count
                succeeded += report.succeeded_count
                failed += report.failed_count
                consecutive = 0
                last_error_code = None
                last_cycle_at = datetime.now(timezone.utc).isoformat()
                status = "running"
                publish()
                if report.idle:
                    wait_fn(float(idle_interval_seconds))
            except Exception as exc:
                consecutive += 1
                last_error_code = (
                    "authorization_denied" if isinstance(exc, PermissionError)
                    else "worker_cycle_failed"
                )
                status = "degraded"
                publish()
                if isinstance(exc, PermissionError):
                    stopped_reason = "authorization_failed"
                    break
                if consecutive >= max_consecutive_errors:
                    stopped_reason = "consecutive_error_limit"
                    break
                delay = min(
                    float(error_backoff_max_seconds),
                    float(error_backoff_initial_seconds) * (2 ** (consecutive - 1)),
                )
                wait_fn(delay)

        if stopped_reason is None:
            stopped_reason = "shutdown" if self.closing or self.closed else "stop_requested"
        status = "stopped"
        publish()
        return snapshot()
