"""Bounded host-invoked supervisor for gate-first mission execution.

The supervisor consumes only already-linked mission tasks. It never creates,
approves, retries, or accepts tasks; task claiming remains inside the
GateFirstCodingWorker and mission/task stores.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

from automation.gate_first_coding_worker import GateFirstCodingWorker
from automation.mission_execution_reconciler import MissionExecutionReconciler
from automation.mission_store import MissionStore


class MissionGateFirstWorkerSupervisor:
    """Execute exact assigned executable tasks and reconcile durable outcomes."""

    def __init__(
        self,
        missions: MissionStore,
        workers: Mapping[str, GateFirstCodingWorker],
        reconciler: MissionExecutionReconciler,
        *,
        authorize_supervision: Callable[[str, str], bool],
    ) -> None:
        if not isinstance(missions, MissionStore):
            raise TypeError("a concrete MissionStore is required")
        if not isinstance(reconciler, MissionExecutionReconciler):
            raise TypeError("a concrete MissionExecutionReconciler is required")
        if reconciler.missions is not missions:
            raise ValueError("reconciler must use the exact mission store")
        if not isinstance(workers, Mapping) or not 1 <= len(workers) <= 32:
            raise ValueError("a bounded specialist-to-worker mapping is required")
        validated: dict[str, GateFirstCodingWorker] = {}
        for specialist_id, worker in workers.items():
            if (
                not isinstance(specialist_id, str) or not specialist_id.strip()
                or len(specialist_id) > 100
                or not isinstance(worker, GateFirstCodingWorker)
                or worker.runtime is not reconciler.runtime
            ):
                raise ValueError("each worker must use the reconciler runtime and an exact specialist key")
            validated[specialist_id] = worker
        if not callable(authorize_supervision):
            raise TypeError("a trusted supervision authorizer is required")
        self.missions = missions
        self.runtime = reconciler.runtime
        self.workers = dict(validated)
        self.reconciler = reconciler
        self._authorize = authorize_supervision

    def run_cycle(
        self, *, owner_id: str, mission_id: str, max_tasks: int = 10,
        should_stop: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        if type(max_tasks) is not int or not 1 <= max_tasks <= 50:
            raise ValueError("max_tasks must be between 1 and 50")
        if should_stop is not None and not callable(should_stop):
            raise TypeError("should_stop must be a trusted callable")
        try:
            allowed = self._authorize(owner_id, mission_id)
        except Exception as exc:
            raise PermissionError("mission execution supervision is unavailable") from exc
        if allowed is not True:
            raise PermissionError("mission execution supervision is not authorized")

        mission = self.missions.get(mission_id=mission_id, owner_id=owner_id)
        counts = {
            "examined": 0, "attempted": 0, "succeeded": 0,
            "failed": 0, "pending": 0, "reconciled": 0,
            "rejected": 0,
        }

        # Recover a prior success/evidence crash window before considering any
        # new claim. This operation is idempotent and never reruns a task.
        before = self.reconciler.reconcile(
            owner_id=owner_id, mission_id=mission_id, max_tasks=200,
        )
        counts["reconciled"] += before["counts"]["reconciled"]

        if mission.status != "active":
            return self._report(owner_id, mission_id, counts, stopped="mission_not_active")

        subtasks = self.missions.list_subtasks(
            mission_id=mission_id, owner_id=owner_id,
        )
        by_id = {item["subtask_id"]: item for item in subtasks}
        links = self.missions.list_task_links(
            mission_id=mission_id, owner_id=owner_id,
        )
        stopped = None
        for link in links:
            if counts["attempted"] >= max_tasks:
                break
            if should_stop is not None:
                try:
                    stop_requested = should_stop()
                except Exception:
                    # A broken cancellation signal must never authorize more work.
                    stopped = "stop_check_unavailable"
                    break
                if stop_requested is True:
                    stopped = "operator_requested"
                    break
                if stop_requested is not False:
                    stopped = "invalid_stop_signal"
                    break
            counts["examined"] += 1
            subtask = by_id.get(link["subtask_id"])
            specialist_id = link["executor_agent_id"]
            if (
                subtask is None or subtask["state"] != "running"
                or subtask["executor_agent_id"] != specialist_id
                or any(by_id.get(dep, {}).get("state") != "succeeded"
                       for dep in subtask["dependencies"])
            ):
                continue
            worker = self.workers.get(specialist_id)
            if worker is None:
                counts["pending"] += 1
                continue
            try:
                resolved_actor = self.reconciler.resolve_task_actor(
                    owner_id=owner_id, mission_id=mission_id,
                    subtask_id=link["subtask_id"], task_id=link["task_id"],
                    specialist_id=specialist_id,
                )
            except PermissionError:
                counts["rejected"] += 1
                continue
            if resolved_actor != worker.actor_id:
                counts["rejected"] += 1
                continue
            # Do not pre-read queued task state with the worker actor:
            # gate-first authorization intentionally grants task reads only
            # after a valid lease. The atomic mission-aware claim below is the
            # authority for owner, state, approval, assignment, spec and digest.
            try:
                result = worker.run_mission_once(
                    missions=self.missions, owner_id=owner_id,
                    mission_id=mission_id, subtask_id=link["subtask_id"],
                    specialist_id=specialist_id, task_id=link["task_id"],
                )
                counts["attempted"] += 1
            except Exception:
                # Approval, lease, registry, capability, and gate preflight
                # failures remain visible as pending; never retry here.
                counts["pending"] += 1
                continue
            if result.state == "succeeded":
                counts["succeeded"] += 1
                after = self.reconciler.reconcile(
                    owner_id=owner_id, mission_id=mission_id, max_tasks=200,
                )
                counts["reconciled"] += after["counts"]["reconciled"]
                counts["pending"] += after["counts"]["pending_evidence"]
            elif result.state == "failed":
                counts["failed"] += 1
            else:
                counts["pending"] += 1

        return self._report(owner_id, mission_id, counts, stopped=stopped)

    def _report(
        self, owner_id: str, mission_id: str, counts: dict[str, int], *,
        stopped: str | None,
    ) -> dict[str, Any]:
        mission = self.missions.get(mission_id=mission_id, owner_id=owner_id)
        return {
            "mission_id": mission_id,
            "mission_version": mission.version,
            "mission_status": mission.status,
            "counts": dict(counts),
            "stopped": stopped,
            "dispatches": 0,
            "retries": 0,
            "automatic_approval": False,
            "automatic_acceptance": False,
            "human_review_required": True,
        }
