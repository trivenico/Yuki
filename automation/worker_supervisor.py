"""Finite-cycle supervision and explicit expired-lease recovery for Yuki workers.

This module does not create background threads or automatically retry failed or
interrupted tasks. Run one cycle from an explicitly managed service/scheduler.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from automation.specialist_worker import SpecialistTaskWorker
from automation.task_runtime import TaskRuntime


@dataclass(frozen=True)
class WorkerCycleReport:
    recovered_task_ids: tuple[str, ...]
    processed_count: int
    succeeded_count: int
    failed_count: int
    idle: bool
    status: str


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
        recovery_actor_id: str | None = None,
        execution_permit: Callable[[], bool] | None = None,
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
        if execution_permit is not None and not callable(execution_permit):
            raise TypeError("execution_permit must be callable or None.")
        self.execution_permit = execution_permit
        self.runtime = runtime
        self.worker = worker
        self.max_tasks_per_cycle = max_tasks_per_cycle
        self.recovery_limit = recovery_limit
        if type(max_workers) is not int or not 1 <= max_workers <= 16:
            raise ValueError("max_workers must be an integer from 1 to 16.")
        self.max_workers = max_workers
        selected_recovery_actor = (
            worker.service_actor_id if recovery_actor_id is None else recovery_actor_id
        )
        if not isinstance(selected_recovery_actor, str) or not selected_recovery_actor.strip() or len(selected_recovery_actor) > 200:
            raise ValueError("recovery_actor_id must be bounded non-empty text.")
        self.recovery_actor_id = selected_recovery_actor.strip()

    def run_cycle(self) -> WorkerCycleReport:
        """Recover expired leases and process at most the configured number of tasks."""
        if self.worker.shutdown_requested:
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0, succeeded_count=0,
                failed_count=0, idle=True, status="stopping",
            )
        # Recovery mutates durable task state too; it is covered by the same
        # host-owned execution permit as claiming and processing work.
        if self.execution_permit is None:
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0, succeeded_count=0,
                failed_count=0, idle=True, status="disabled",
            )
        try:
            permitted = self.execution_permit() is True
        except Exception:
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0, succeeded_count=0,
                failed_count=0, idle=True, status="permit_error",
            )
        if not permitted:
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0, succeeded_count=0,
                failed_count=0, idle=True, status="disabled",
            )
        recovered = self.runtime.recover_expired(
            actor_id=self.recovery_actor_id,
            limit=self.recovery_limit,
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
        idle = processed == 0 and not recovered
        return WorkerCycleReport(
            recovered_task_ids=tuple(record.task_id for record in recovered),
            processed_count=processed,
            succeeded_count=succeeded,
            failed_count=failed,
            idle=idle,
            status=("idle" if processed == 0 and not recovered else
                    "recovered" if processed == 0 else "completed"),
        )
