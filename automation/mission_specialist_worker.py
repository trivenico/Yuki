"""Mission-scoped specialist worker with pre-claim assignment verification.

Only explicitly linked, owner-matched, approved ordinary tasks are eligible.
The worker claims an exact task ID so unrelated queued work is never consumed.
"""
from __future__ import annotations

from typing import Callable, Mapping

from automation.mission_store import MissionConflict, MissionStore
from automation.specialist_result import SpecialistResult
from automation.task_runtime import TaskRuntime, TaskRecord
from automation.workflow_store import WorkflowConflict


class MissionSpecialistWorker:
    """Execute at most one approved task assigned to this specialist in a mission."""

    def __init__(
        self,
        missions: MissionStore,
        runtime: TaskRuntime,
        *,
        specialist_id: str,
        worker_id: str,
        service_actor_id: str,
        handlers: Mapping[str, Callable[[str], str]],
        authorize_assignment: Callable[[str, str, str, str], bool],
        execute_bounded: Callable[[Callable[[str], str], str, int], str],
        handler_timeout_seconds: int = 120,
    ):
        if not isinstance(missions, MissionStore) or not isinstance(runtime, TaskRuntime):
            raise TypeError("concrete mission and task runtime dependencies are required")
        if missions.database_path != runtime.store.database_path:
            raise ValueError("mission and workflow stores must share one database")
        for value, label in (
            (specialist_id, "specialist_id"), (worker_id, "worker_id"),
            (service_actor_id, "service_actor_id"),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{label} must be bounded non-empty text")
        if not isinstance(handlers, Mapping) or set(handlers) != {specialist_id}:
            raise ValueError("worker must receive exactly its own specialist handler")
        handler = handlers[specialist_id]
        if not callable(handler) or not callable(authorize_assignment) or not callable(execute_bounded):
            raise TypeError("specialist handler, trusted assignment authorizer and bounded executor are required")
        if type(handler_timeout_seconds) is not int or not 1 <= handler_timeout_seconds <= 3600:
            raise ValueError("handler_timeout_seconds must be between 1 and 3600")
        self.missions = missions
        self.runtime = runtime
        self.specialist_id = specialist_id
        self.worker_id = worker_id
        self.service_actor_id = service_actor_id
        self.handler = handler
        self._authorize_assignment = authorize_assignment
        self._execute_bounded = execute_bounded
        self.handler_timeout_seconds = handler_timeout_seconds

    def run_once(self, *, owner_id: str, mission_id: str) -> TaskRecord | None:
        """Validate mission linkage before atomically claiming an exact task."""
        try:
            allowed = self._authorize_assignment(
                owner_id, mission_id, self.specialist_id, self.worker_id
            )
        except Exception as exc:
            raise PermissionError("mission worker assignment is unavailable") from exc
        if allowed is not True:
            raise PermissionError("mission worker assignment is not authorized")

        mission = self.missions.get(mission_id=mission_id, owner_id=owner_id)
        if mission.status != "active":
            return None
        # This text-only specialist worker is not a gate-first executable worker.
        # Capability-constrained mission tasks must never fall back to this path.
        capability_requirements = {
            item["subtask_id"]: tuple(item.get("required_capabilities", ()))
            for item in mission.plan["subtasks"]
        }
        subtasks = self.missions.list_subtasks(mission_id=mission_id, owner_id=owner_id)
        subtask_by_id = {item["subtask_id"]: item for item in subtasks}
        links = self.missions.list_task_links(mission_id=mission_id, owner_id=owner_id)
        for link in links:
            if link["executor_agent_id"] != self.specialist_id:
                continue
            assigned = subtask_by_id.get(link["subtask_id"])
            if (
                assigned is None or assigned["state"] != "running"
                or capability_requirements.get(link["subtask_id"], ())
                or any(
                    subtask_by_id.get(dependency, {}).get("state") != "succeeded"
                    for dependency in assigned["dependencies"]
                )
            ):
                continue
            task_id = link["task_id"]
            try:
                candidate = self.runtime.get(actor_id=self.service_actor_id, task_id=task_id)
            except KeyError:
                continue
            if candidate.owner_id != owner_id:
                raise PermissionError("linked task owner does not match mission owner")
            if not candidate.name.startswith(f"agent-{self.specialist_id}-"):
                raise PermissionError("linked task specialist identity does not match assignment")
            if (
                candidate.state != "queued"
                or len(candidate.steps) != 1
                or candidate.steps[0].get("action") != "emit"
                or candidate.steps[0].get("requires_approval") is not True
                or candidate.agent_execution_spec_id is not None
            ):
                continue
            try:
                claimed = self.runtime.claim_mission_task(
                    missions=self.missions,
                    actor_id=self.service_actor_id,
                    owner_id=owner_id,
                    mission_id=mission_id,
                    subtask_id=link["subtask_id"],
                    specialist_id=self.specialist_id,
                    task_id=task_id,
                    worker_id=self.worker_id,
                )
            except (WorkflowConflict, MissionConflict):
                # Another worker or an approval/dependency/state transition won the race.
                continue
            return self._execute(claimed)
        return None

    def _execute(self, claimed: TaskRecord) -> TaskRecord:
        try:
            argument = claimed.steps[0].get("argument", "")
            output = self._execute_bounded(
                self.handler, argument, self.handler_timeout_seconds,
            )
            current = self.runtime.get(actor_id=self.service_actor_id, task_id=claimed.task_id)
            if current.state == "cancelled":
                return current
            if current.state != "running" or current.lease_owner != self.worker_id:
                raise RuntimeError("task lease is no longer owned by this worker")
            if not isinstance(output, str) or not output.strip():
                raise ValueError("specialist returned an empty result")
            envelope = SpecialistResult(
                specialist=self.specialist_id, output=output[:12000]
            ).to_payload()
            return self.runtime.complete(
                actor_id=self.service_actor_id, task_id=claimed.task_id,
                expected_version=claimed.version, worker_id=self.worker_id,
                result=envelope,
            )
        except Exception:
            current = self.runtime.get(actor_id=self.service_actor_id, task_id=claimed.task_id)
            if current.state != "running" or current.lease_owner != self.worker_id:
                raise
            return self.runtime.fail(
                actor_id=self.service_actor_id, task_id=claimed.task_id,
                expected_version=current.version, worker_id=self.worker_id,
                error_code="specialist_handler_failed",
            )
