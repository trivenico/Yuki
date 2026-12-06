"""Crash-safe reconciliation for mission-linked executable tasks.

This service never dispatches or reruns work. It only reflects authoritative
workflow success after the task's durable evidence event is present. A trusted
host callback may promote an already-staged evidence receipt; its output is
never trusted without rereading the workflow journal.
"""
from __future__ import annotations

from typing import Any, Callable

from automation.mission_store import MissionStore
from automation.task_runtime import TaskRuntime


class MissionExecutionReconciler:
    """Idempotently reconcile succeeded executable tasks into mission state."""

    def __init__(
        self,
        missions: MissionStore,
        runtime: TaskRuntime,
        *,
        authorize_reconciliation: Callable[[str, str], bool],
        resolve_task_actor: Callable[[str, str, str, str, str], str],
        recover_evidence: Callable[[str, str, str], Any] | None = None,
    ) -> None:
        if not isinstance(missions, MissionStore) or not isinstance(runtime, TaskRuntime):
            raise TypeError("concrete mission and task runtime stores are required")
        if missions.database_path != runtime.store.database_path:
            raise ValueError("mission and task runtime must share the exact workflow database")
        if not callable(authorize_reconciliation) or not callable(resolve_task_actor):
            raise TypeError("trusted reconciliation authorization and task-actor resolvers are required")
        if recover_evidence is not None and not callable(recover_evidence):
            raise TypeError("recover_evidence must be a trusted callable")
        self.missions = missions
        self.runtime = runtime
        self._authorize = authorize_reconciliation
        self._resolve_task_actor = resolve_task_actor
        self._recover_evidence = recover_evidence

    def resolve_task_actor(
        self, *, owner_id: str, mission_id: str, subtask_id: str,
        task_id: str, specialist_id: str,
    ) -> str:
        """Resolve the trusted worker principal for one exact mission link."""
        try:
            actor = self._resolve_task_actor(
                owner_id, mission_id, subtask_id, task_id, specialist_id,
            )
        except Exception as exc:
            raise PermissionError("trusted task actor resolution is unavailable") from exc
        if (
            not isinstance(actor, str) or not actor.strip()
            or len(actor) > 200 or "\\x00" in actor
        ):
            raise PermissionError("trusted task actor resolution returned an invalid principal")
        return actor.strip()

    def reconcile(
        self, *, owner_id: str, mission_id: str, max_tasks: int = 200,
    ) -> dict[str, Any]:
        if type(max_tasks) is not int or not 1 <= max_tasks <= 200:
            raise ValueError("max_tasks must be between 1 and 200")
        try:
            authorized = self._authorize(owner_id, mission_id)
        except Exception as exc:
            raise PermissionError("mission reconciliation authorization is unavailable") from exc
        if authorized is not True:
            raise PermissionError("mission reconciliation is not authorized")

        # These owner-scoped reads independently enforce mission authorization.
        links = self.missions.list_task_links(mission_id=mission_id, owner_id=owner_id)
        subtasks = self.missions.list_subtasks(mission_id=mission_id, owner_id=owner_id)
        states = {item["subtask_id"]: item for item in subtasks}
        counts = {
            "examined": 0, "reconciled": 0, "already_reconciled": 0,
            "evidence_recovered": 0, "pending_workflow": 0,
            "pending_evidence": 0, "rejected": 0,
        }
        for link in links[:max_tasks]:
            subtask = states.get(link["subtask_id"])
            if subtask is None or subtask.get("source_task_id") != link["task_id"]:
                counts["rejected"] += 1
                continue
            if subtask["state"] == "succeeded":
                counts["already_reconciled"] += 1
                continue
            if subtask["state"] != "running":
                continue
            counts["examined"] += 1
            try:
                task_actor = self.resolve_task_actor(
                    owner_id=owner_id, mission_id=mission_id,
                    subtask_id=link["subtask_id"], task_id=link["task_id"],
                    specialist_id=link["executor_agent_id"],
                )
                task = self.runtime.get(actor_id=task_actor, task_id=link["task_id"])
            except Exception:
                counts["rejected"] += 1
                continue
            expected_prefix = f"agent-{link['executor_agent_id']}-"
            if (
                task.owner_id != owner_id
                or task.agent_execution_spec_id is None
                or not task.name.startswith(expected_prefix)
            ):
                counts["rejected"] += 1
                continue
            if task.state != "succeeded":
                counts["pending_workflow"] += 1
                continue

            try:
                events = self.runtime.events(actor_id=task_actor, task_id=link["task_id"])
                registered = any(event.kind == "task.evidence.registered" for event in events)
                recovered = False
                if not registered and self._recover_evidence is not None:
                    # The callback can only recover staged output for this exact
                    # succeeded task. Re-read durable state after it returns.
                    self._recover_evidence(owner_id, task_actor, link["task_id"])
                    events = self.runtime.events(actor_id=task_actor, task_id=link["task_id"])
                    registered = any(
                        event.kind == "task.evidence.registered" for event in events
                    )
                    recovered = registered
                if not registered:
                    counts["pending_evidence"] += 1
                    continue
                if recovered:
                    counts["evidence_recovered"] += 1
                self.missions.mark_source_task_succeeded(
                    owner_id=owner_id, mission_id=mission_id,
                    subtask_id=link["subtask_id"], task_id=link["task_id"],
                )
                counts["reconciled"] += 1
            except Exception:
                # A crash, stale link, invalid receipt or authorization failure
                # remains pending; never dispatch or infer task success here.
                counts["pending_evidence"] += 1

        mission = self.missions.get(mission_id=mission_id, owner_id=owner_id)
        return {
            "mission_id": mission_id,
            "mission_version": mission.version,
            "counts": counts,
            "dispatches": 0,
            "retries": 0,
            "automatic_approval": False,
            "mission_accepted": False,
        }
