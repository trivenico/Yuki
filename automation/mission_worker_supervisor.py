"""Bounded, host-invoked supervisor for mission-scoped specialist workers.

This supervisor does not create schedules or approve tasks. It recovers the
workflow-success/mission-reconciliation crash window and executes only the
workers already bound to exact specialist identities.
"""
from __future__ import annotations

from typing import Callable, Mapping, Any

from automation.mission_orchestration import MissionOrchestrationService
from automation.mission_specialist_worker import MissionSpecialistWorker
from automation.mission_store import MissionStore


class MissionWorkerSupervisor:
    """Run a finite mission worker cycle and reconcile durable task outcomes."""

    def __init__(
        self,
        missions: MissionStore,
        orchestration: MissionOrchestrationService,
        workers: Mapping[str, MissionSpecialistWorker],
        *,
        authorize_supervision: Callable[[str, str], bool],
    ):
        if not isinstance(missions, MissionStore) or not isinstance(
            orchestration, MissionOrchestrationService
        ):
            raise TypeError("concrete mission and orchestration services are required")
        if orchestration.missions is not missions:
            raise ValueError("orchestration must use the exact mission store")
        if not isinstance(workers, Mapping) or not 1 <= len(workers) <= 32:
            raise ValueError("a bounded specialist worker mapping is required")
        validated = {}
        for specialist_id, worker in workers.items():
            if (
                not isinstance(specialist_id, str) or not specialist_id
                or not isinstance(worker, MissionSpecialistWorker)
                or worker.specialist_id != specialist_id
                or worker.missions is not missions
                or worker.runtime is not orchestration.runtime
            ):
                raise ValueError("each worker must be bound to its exact specialist and shared stores")
            validated[specialist_id] = worker
        if not callable(authorize_supervision):
            raise TypeError("a trusted mission supervision authorizer is required")
        self.missions = missions
        self.orchestration = orchestration
        self.workers = dict(validated)
        self._authorize = authorize_supervision

    def run_cycle(
        self,
        *,
        owner_id: str,
        mission_id: str,
        max_tasks: int = 20,
        should_stop: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        if type(max_tasks) is not int or not 1 <= max_tasks <= 100:
            raise ValueError("max_tasks must be between 1 and 100")
        if should_stop is not None and not callable(should_stop):
            raise TypeError("should_stop must be callable")
        try:
            allowed = self._authorize(owner_id, mission_id)
        except Exception as exc:
            raise PermissionError("mission supervision authorization is unavailable") from exc
        if allowed is not True:
            raise PermissionError("mission supervision is not authorized")

        mission = self.missions.get(mission_id=mission_id, owner_id=owner_id)
        counts = {
            "attempted": 0, "succeeded": 0, "failed": 0,
            "cancelled": 0, "reconciled": 0, "reconciliation_pending": 0,
            "worker_errors": 0,
        }
        interrupted = False

        # Recover a crash after a workflow task succeeded but before the mission
        # aggregate was advanced. This path never reruns the specialist handler.
        counts["reconciled"] += self._reconcile_succeeded(owner_id, mission_id)

        specialist_ids = sorted(self.workers)
        while counts["attempted"] < max_tasks:
            made_progress = False
            for specialist_id in specialist_ids:
                if counts["attempted"] >= max_tasks:
                    break
                if should_stop is not None:
                    try:
                        stop = should_stop()
                    except Exception:
                        interrupted = True
                        break
                    if type(stop) is not bool:
                        interrupted = True
                        break
                    if stop:
                        interrupted = True
                        break
                worker = self.workers[specialist_id]
                try:
                    result = worker.run_once(owner_id=owner_id, mission_id=mission_id)
                except Exception:
                    counts["worker_errors"] += 1
                    continue
                if result is None:
                    continue
                made_progress = True
                counts["attempted"] += 1
                if result.state == "succeeded":
                    counts["succeeded"] += 1
                    try:
                        links = self.missions.list_task_links(
                            mission_id=mission_id, owner_id=owner_id,
                        )
                        link = next(
                            (item for item in links if item["task_id"] == result.task_id),
                            None,
                        )
                        if link is None or link["executor_agent_id"] != specialist_id:
                            counts["reconciliation_pending"] += 1
                        else:
                            self.missions.mark_source_task_succeeded(
                                owner_id=owner_id, mission_id=mission_id,
                                subtask_id=link["subtask_id"], task_id=result.task_id,
                            )
                            counts["reconciled"] += 1
                    except Exception:
                        counts["reconciliation_pending"] += 1
                elif result.state == "failed":
                    counts["failed"] += 1
                elif result.state == "cancelled":
                    counts["cancelled"] += 1
            if interrupted or not made_progress:
                break

        projection = self.orchestration.report(actor_id=owner_id, mission_id=mission_id)
        return {
            "mission_id": mission_id,
            "mission_version": projection["mission_version"],
            "mission_status": projection["mission_status"],
            "counts": counts,
            "remaining_ready_subtasks": projection["ready_subtasks"],
            "interrupted": interrupted,
            "idle": (
                not interrupted and counts["attempted"] == 0
                and counts["reconciled"] == 0 and counts["worker_errors"] == 0
            ),
            "automatic_approval": False,
            "automatic_retry": False,
            "human_review_required": True,
        }

    def _reconcile_succeeded(self, owner_id: str, mission_id: str) -> int:
        links = self.missions.list_task_links(mission_id=mission_id, owner_id=owner_id)
        subtask_states = {
            item["subtask_id"]: item["state"]
            for item in self.missions.list_subtasks(
                mission_id=mission_id, owner_id=owner_id,
            )
        }
        reconciled = 0
        for link in links:
            if subtask_states.get(link["subtask_id"]) != "running":
                continue
            worker = self.workers.get(link["executor_agent_id"])
            if worker is None:
                continue
            try:
                task = worker.runtime.get(
                    actor_id=worker.service_actor_id, task_id=link["task_id"],
                )
                if task.owner_id != owner_id or task.state != "succeeded":
                    continue
                self.missions.mark_source_task_succeeded(
                    owner_id=owner_id, mission_id=mission_id,
                    subtask_id=link["subtask_id"], task_id=link["task_id"],
                )
                reconciled += 1
            except Exception:
                # Preserve a recoverable pending state; do not invent success.
                continue
        return reconciled
