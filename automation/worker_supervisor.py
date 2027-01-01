"""Finite-cycle supervision and explicit expired-lease recovery for Yuki workers.

This module does not create background threads or automatically retry failed or
interrupted tasks. Run one cycle from an explicitly managed service/scheduler.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from threading import Lock
from time import monotonic
from typing import Callable

from automation.agent_health import AgentHealthStore
from automation.specialist_worker import SpecialistTaskWorker
from automation.task_runtime import TaskRuntime


@dataclass(frozen=True)
class WorkerCycleReport:
    recovered_task_ids: tuple[str, ...]
    processed_count: int
    succeeded_count: int
    failed_count: int
    idle: bool
    recovery_batch_full: bool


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
    """Run a bounded cycle: journal expired leases, then process a finite task batch."""

    def __init__(
        self,
        runtime: TaskRuntime,
        worker: SpecialistTaskWorker,
        *,
        max_tasks_per_cycle: int = 10,
        recovery_limit: int = 50,
        max_workers: int = 1,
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
        self.runtime = runtime
        self.worker = worker
        self.max_tasks_per_cycle = max_tasks_per_cycle
        self.recovery_limit = recovery_limit
        if type(max_workers) is not int or not 1 <= max_workers <= 16:
            raise ValueError("max_workers must be an integer from 1 to 16.")
        if agent_health_store is not None and not isinstance(agent_health_store, AgentHealthStore):
            raise TypeError("agent_health_store must be an AgentHealthStore.")
        self.agent_health_store = agent_health_store
        self.max_workers = max_workers
        self._cycle_lock = Lock()

    def run_cycle(self) -> WorkerCycleReport:
        """Run one non-overlapping cycle scoped to the worker's current owner."""
        if not self._cycle_lock.acquire(blocking=False):
            raise RuntimeError("a worker cycle is already running.")
        try:
            return self._run_cycle()
        finally:
            self._cycle_lock.release()

    def _run_cycle(self) -> WorkerCycleReport:
        # A shutting-down host must not begin another recovery or dispatch cycle.
        # In-flight work is left to the lease-expiry recovery path on next startup.
        if self.worker.shutdown_event.is_set():
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0, succeeded_count=0,
                failed_count=0, idle=True, recovery_batch_full=False,
            )
        owner_id = None
        if self.worker.owner_id_provider is not None:
            owner_id = self.worker.owner_id_provider()
            if owner_id is None:
                return WorkerCycleReport(
                    recovered_task_ids=(), processed_count=0, succeeded_count=0,
                    failed_count=0, idle=True, recovery_batch_full=False,
                )
            if (not isinstance(owner_id, str) or not owner_id.strip()
                    or len(owner_id) > 256
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)):
                raise ValueError("worker owner identity is invalid.")
        recovered = self.runtime.recover_expired(
            actor_id=self.worker.service_actor_id,
            limit=self.recovery_limit, owner_id=owner_id,
        )
        # Shutdown may arrive while the bounded recovery transaction is running.
        # Preserve the recovery journal, but never begin fresh handler execution
        # after the host has crossed its shutdown boundary.
        if self.worker.shutdown_event.is_set():
            return WorkerCycleReport(
                recovered_task_ids=tuple(record.task_id for record in recovered),
                processed_count=0, succeeded_count=0, failed_count=0,
                idle=not recovered,
                recovery_batch_full=len(recovered) == self.recovery_limit,
            )
        if self.max_workers == 1:
            results = []
            for _ in range(self.max_tasks_per_cycle):
                result = self.worker.run_once()
                if result is None:
                    break
                results.append(result)
        else:
            results = list(self.worker.run_concurrently(
                max_workers=self.max_workers,
                max_tasks=self.max_tasks_per_cycle,
            ))
        processed = len(results)
        succeeded = sum(result.state == "succeeded" for result in results)
        failed = sum(result.state == "failed" for result in results)
        # A cycle that recovered expired leases performed useful work even
        # when no queued task was available to execute.
        idle = processed == 0 and not recovered
        return WorkerCycleReport(
            recovered_task_ids=tuple(record.task_id for record in recovered),
            processed_count=processed,
            succeeded_count=succeeded,
            failed_count=failed,
            idle=idle,
            recovery_batch_full=len(recovered) == self.recovery_limit,
        )

    def run_forever(
        self, *, stop_event=None, idle_interval_seconds: float = 1.0,
        error_backoff_initial_seconds: float = 0.5,
        error_backoff_max_seconds: float = 30.0,
        max_consecutive_errors: int = 8,
        wait: Callable[[float], object] | None = None,
        on_health: Callable[[WorkerServiceHealth], object] | None = None,
    ) -> WorkerServiceHealth:
        """Run explicitly under a host-managed lifecycle; never spawns a thread.

        Stop is observed between bounded cycles and during idle/backoff waits.
        It cannot interrupt a synchronous provider call already in progress.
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
        stop = stop_event if stop_event is not None else self.worker.shutdown_event
        if not callable(getattr(stop, "is_set", None)):
            raise TypeError("stop_event must provide is_set().")
        wait_fn = wait if wait is not None else getattr(stop, "wait", None)
        if not callable(wait_fn):
            raise TypeError("wait must be callable or stop_event must provide wait().")
        worker_stop = self.worker.shutdown_event

        def stop_requested() -> bool:
            return bool(stop.is_set() or worker_stop.is_set())

        def wait_for_stop(seconds: float) -> None:
            if wait is not None:
                # Injectable waits are intended for deterministic tests and
                # host adapters; the host adapter owns its own interruption.
                wait_fn(seconds)
                return
            deadline = monotonic() + seconds
            while not stop_requested():
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return
                # The caller's stop event may differ from the worker's event.
                # Poll in short bounded slices so worker.close() is observed.
                stop.wait(min(remaining, 0.25))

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
                    # Telemetry must never prevent task processing or shutdown.
                    pass
            if on_health is not None:
                try:
                    on_health(snapshot())
                except Exception:
                    # Observer callbacks are telemetry; they cannot own worker health.
                    pass

        status = "running"
        publish()
        while not stop_requested():
            try:
                report = self.run_cycle()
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
                    wait_for_stop(float(idle_interval_seconds))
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
                wait_for_stop(delay)
        if stopped_reason is None:
            stopped_reason = "stop_requested"
        status = "stopped"
        publish()
        return snapshot()
