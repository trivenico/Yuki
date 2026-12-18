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
        self.runtime, self.worker = runtime, worker
        self.agent_health_store = agent_health_store
        self.max_tasks_per_cycle = max_tasks_per_cycle
        self.recovery_limit = recovery_limit
        self.max_workers = max_workers
        self._cycle_lock = threading.Lock()
        self._closing = threading.Event()
        self._closed = False

    def run_cycle(self, *, stop_event=None) -> WorkerCycleReport:
        """Reject overlapping cycles and optionally stop claiming between tasks."""
        if stop_event is not None and not callable(getattr(stop_event, "is_set", None)):
            raise TypeError("stop_event must expose is_set().")
        if self._closing.is_set():
            raise RuntimeError("worker supervisor is closed.")
        if not self._cycle_lock.acquire(blocking=False):
            raise RuntimeError("a worker cycle is already running.")
        try:
            if self._closing.is_set() or self._closed:
                raise RuntimeError("worker supervisor is closed.")
            return self._run_cycle(stop_event=stop_event)
        finally:
            self._cycle_lock.release()

    def close(self) -> None:
        """Stop accepting cycles and wait for any active bounded cycle to finish.

        Provider handlers are not force-killed: acquiring the cycle lock drains
        the in-flight cycle before the application releases its provider.
        """
        # Publish shutdown intent before waiting for the active cycle. This
        # closes the gap where a new cycle could enter after the current cycle
        # releases its lock but before close() acquires it.
        self._closing.set()
        with self._cycle_lock:
            self._closed = True

    def _run_cycle(self, *, stop_event=None) -> WorkerCycleReport:
        """Recover and process a bounded batch for the current authenticated owner."""
        # A stop may arrive after run_forever's loop condition but before this
        # cycle starts. Do not mutate task state once shutdown is already requested.
        if stop_event is not None and stop_event.is_set():
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0,
                succeeded_count=0, failed_count=0, idle=True,
            )
        owner_id = None
        if self.worker.owner_id_provider is not None:
            owner_id = self.worker.owner_id_provider()
            if owner_id is None:
                return WorkerCycleReport(
                    recovered_task_ids=(), processed_count=0,
                    succeeded_count=0, failed_count=0, idle=True,
                )
            if (not isinstance(owner_id, str) or not owner_id.strip()
                    or len(owner_id) > 200 or "\x00" in owner_id):
                raise ValueError("worker owner identity is invalid.")
        recovered = self.runtime.recover_expired(
            actor_id=self.worker.service_actor_id,
            limit=self.recovery_limit,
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
        wait_fn = wait if wait is not None else getattr(stop, "wait", None)
        if not callable(wait_fn):
            raise TypeError("wait must be callable or stop_event must provide wait().")
        if on_health is not None and not callable(on_health):
            raise TypeError("on_health must be callable.")
        # A closed supervisor is a terminal lifecycle object. Reject startup
        # before publishing a misleading healthy heartbeat or entering backoff.
        if self._closing.is_set() or self._closed:
            raise RuntimeError("worker supervisor is closed.")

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
        while not stop.is_set() and not self._closing.is_set() and not self._closed:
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
                # close() may win the race after the loop condition but before
                # run_cycle acquires its lock. Treat that as orderly shutdown,
                # not a worker failure or a reason to enter retry backoff.
                if self._closing.is_set() or self._closed:
                    stopped_reason = "supervisor_closed"
                    break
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
            stopped_reason = (
                "supervisor_closed" if self._closing.is_set() or self._closed
                else "stop_requested"
            )
        status = "stopped"
        publish()
        return snapshot()
