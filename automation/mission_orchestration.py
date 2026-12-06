"""Read-only mission orchestration projection.

This service reports dependency readiness and task execution state. It never
creates, claims, approves, dispatches, retries, or completes workflow tasks.
"""
from __future__ import annotations

from typing import Any

from automation.mission_store import MissionStore
from automation.task_runtime import TaskRuntime

_MAX_SUBTASKS = 200


class MissionOrchestrationService:
    """Build an owner-authorized, bounded view of mission execution readiness."""

    def __init__(self, missions: MissionStore, runtime: TaskRuntime):
        if not isinstance(missions, MissionStore):
            raise TypeError("missions must be a MissionStore")
        if not isinstance(runtime, TaskRuntime):
            raise TypeError("runtime must be a TaskRuntime")
        if missions.database_path != runtime.store.database_path:
            raise ValueError("mission and task stores must share the same database")
        self.missions = missions
        self.runtime = runtime

    def report(self, *, actor_id: str, mission_id: str) -> dict[str, Any]:
        mission = self.missions.get(mission_id=mission_id, owner_id=actor_id)
        subtasks = self.missions.list_subtasks(mission_id=mission_id, owner_id=actor_id)
        links = self.missions.list_task_links(mission_id=mission_id, owner_id=actor_id)
        if len(subtasks) > _MAX_SUBTASKS:
            raise ValueError("mission exceeds orchestration report bound")
        link_by_subtask = {item["subtask_id"]: item for item in links}
        state_by_id = {item["subtask_id"]: item["state"] for item in subtasks}
        rows: list[dict[str, Any]] = []
        counts = {
            "ready": 0, "blocked": 0, "running": 0, "succeeded": 0,
            "needs_work": 0, "cancelled": 0, "awaiting_approval": 0,\n            "awaiting_mission_reconciliation": 0, "execution_failed": 0,
            "execution_unavailable": 0,
        }
        for item in subtasks:
            sid = item["subtask_id"]
            linked = link_by_subtask.get(sid)
            task_id = linked["task_id"] if linked else None
            task_state = None
            execution_status = "not_created"
            if task_id:
                try:
                    task = self.runtime.get(actor_id=actor_id, task_id=task_id)
                    if task.owner_id != actor_id:
                        raise PermissionError("linked task owner does not match mission principal")
                    task_state = task.state
                    execution_status = task.state
                except KeyError:
                    execution_status = "unavailable"
                    counts["execution_unavailable"] += 1
            dependencies = item["dependencies"]
            unmet = [dep for dep in dependencies if state_by_id.get(dep) != "succeeded"]
            mission_state = item["state"]
            if mission_state == "succeeded":
                status = "succeeded"
            elif mission_state == "cancelled":
                status = "cancelled"
            elif mission_state == "needs_work":
                status = "needs_work"
            elif mission_state == "running":
                if task_state == "failed":
                    status = "execution_failed"
                elif task_state == "queued":
                    status = "awaiting_approval"
                elif task_state == "succeeded":
                    status = "awaiting_mission_reconciliation"
                elif task_state == "cancelled":
                    status = "cancelled"
                elif execution_status == "unavailable":
                    status = "execution_unavailable"
                else:
                    status = "running"
            elif unmet:
                status = "blocked"
            else:
                status = "ready"
            counts[status] = counts.get(status, 0) + 1
            rows.append({
                "subtask_id": sid,
                "assigned_specialist": item["executor_agent_id"],
                "mission_state": mission_state,
                "orchestration_status": status,
                "dependencies": dependencies,
                "unmet_dependencies": unmet,
                "task_id": task_id,
                "execution_status": execution_status,
            })
        ready = [row["subtask_id"] for row in rows if row["orchestration_status"] == "ready"]
        return {
            "mission_id": mission.mission_id,
            "plan_id": mission.plan_id,
            "mission_version": mission.version,
            "mission_status": mission.status,
            "subtasks": rows,
            "counts": counts,
            "ready_subtasks": ready,
            "automatic_actions_taken": 0,
            "execution_mode": "read_only_orchestration_projection",
            "human_approval_required_for_consequential_actions": True,
        }
