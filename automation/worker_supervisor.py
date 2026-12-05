"""Finite-cycle supervision and explicit expired-lease recovery for Yuki workers.

This module does not create background threads or automatically retry failed or
interrupted tasks. Run one cycle from an explicitly managed service/scheduler.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from automation.specialist_worker import SpecialistTaskWorker
from automation.task_runtime import TaskRuntime
from automation.worker_health_store import WorkerHealthEventStore


@dataclass(frozen=True)
class WorkerCycleReport:
    recovered_task_ids: tuple[str, ...]
    processed_count: int
    succeeded_count: int
    failed_count: int
    idle: bool
    status: str
    telemetry_degraded: bool = False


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
        event_store: WorkerHealthEventStore | None = None,
        owner_id: str | None = None,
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
        if event_store is not None and not isinstance(event_store, WorkerHealthEventStore):
            raise TypeError("event_store must be a WorkerHealthEventStore or None")
        if event_store is not None and (not isinstance(owner_id, str) or not owner_id.strip()):
            raise ValueError("owner_id is required when event_store is configured")
        self.event_store = event_store
        self.owner_id = owner_id.strip() if isinstance(owner_id, str) else None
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

    def _record(self, kind: str, metadata: dict | None = None) -> bool:
        if self.event_store is None:
            return True
        try:
            self.event_store.append(
                owner_id=self.owner_id,
                worker_id=self.worker.worker_id,
                kind=kind,
                actor_id=self.recovery_actor_id,
                metadata=metadata,
            )
            return True
        except Exception:
            # Observability must not grant, deny, or interrupt task execution.
            return False

    def run_cycle(self) -> WorkerCycleReport:
        """Recover expired leases and process at most the configured number of tasks."""
        if self.worker.shutdown_requested:
            recorded = self._record("supervisor_cycle_completed", {
                "status": "stopping", "processed_count": 0,
                "succeeded_count": 0, "failed_count": 0, "recovered_count": 0,
            })
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0, succeeded_count=0,
                failed_count=0, idle=True,
                status="stopping" if recorded else "telemetry_degraded",
                telemetry_degraded=not recorded,
            )
        # Recovery mutates durable task state too; it is covered by the same
        # host-owned execution permit as claiming and processing work.
        if self.execution_permit is None:
            recorded = self._record("supervisor_cycle_completed", {
                "status": "disabled", "processed_count": 0,
                "succeeded_count": 0, "failed_count": 0, "recovered_count": 0,
            })
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0, succeeded_count=0,
                failed_count=0, idle=True,
                status="disabled" if recorded else "telemetry_degraded",
                telemetry_degraded=not recorded,
            )
        try:
            permitted = self.execution_permit() is True
        except Exception:
            recorded = self._record("supervisor_cycle_completed", {
                "status": "permit_error", "processed_count": 0,
                "succeeded_count": 0, "failed_count": 0, "recovered_count": 0,
            })
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0, succeeded_count=0,
                failed_count=0, idle=True,
                status="permit_error" if recorded else "telemetry_degraded",
                telemetry_degraded=not recorded,
            )
        if not permitted:
            recorded = self._record("supervisor_cycle_completed", {
                "status": "disabled", "processed_count": 0,
                "succeeded_count": 0, "failed_count": 0, "recovered_count": 0,
            })
            return WorkerCycleReport(
                recovered_task_ids=(), processed_count=0, succeeded_count=0,
                failed_count=0, idle=True,
                status="disabled" if recorded else "telemetry_degraded",
                telemetry_degraded=not recorded,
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
        recovered_count = len(recovered)
        telemetry_ok = True
        if recovered_count:
            telemetry_ok = self._record("lease_recovered", {"recovered_count": recovered_count}) and telemetry_ok
        telemetry_ok = self._record("supervisor_cycle_completed", {
            "status": "idle" if idle else ("recovered" if processed == 0 else "completed"),
            "processed_count": processed,
            "succeeded_count": succeeded,
            "failed_count": failed,
            "recovered_count": recovered_count,
        }) and telemetry_ok
        return WorkerCycleReport(
            recovered_task_ids=tuple(record.task_id for record in recovered),
            processed_count=processed,
            succeeded_count=succeeded,
            failed_count=failed,
            idle=idle,
            status=("telemetry_degraded" if not telemetry_ok else
                    "idle" if processed == 0 and not recovered else
                    "recovered" if processed == 0 else "completed"),
            telemetry_degraded=not telemetry_ok,
        )
