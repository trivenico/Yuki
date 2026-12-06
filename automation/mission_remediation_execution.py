"""Approval-gated materialization of mission remediation proposals.

Only creates queued, approval-gated specialist tasks. It never approves,
claims, executes, retries, or completes workflow tasks.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Callable

from automation.mission_remediation_store import MissionRemediationStore
from automation.mission_store import MissionStore
from automation.mission_orchestration import MissionOrchestrationService
from automation.task_runtime import TaskRuntime

_SPECIALIST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")


class MissionRemediationExecutionError(RuntimeError):
    """A remediation proposal could not be safely materialized."""


class MissionRemediationExecutionCoordinator:
    def __init__(
        self, remediation: MissionRemediationStore, missions: MissionStore,
        runtime: TaskRuntime, orchestration: MissionOrchestrationService, *,
        resolve_task_definition: Callable[[str, tuple[str, ...], str], Any],
        authorize_execution: Callable[[str, str, str], bool],
        policy_check: Callable[[str, str, str, str, str, str], bool],
    ):
        if not isinstance(remediation, MissionRemediationStore):
            raise TypeError("a concrete MissionRemediationStore is required")
        if not isinstance(missions, MissionStore) or not isinstance(runtime, TaskRuntime):
            raise TypeError("concrete MissionStore and TaskRuntime dependencies are required")
        if not isinstance(orchestration, MissionOrchestrationService):
            raise TypeError("a MissionOrchestrationService is required")
        if remediation.missions is not missions or remediation.database_path != missions.database_path:
            raise ValueError("remediation and mission stores must share the exact mission aggregate")
        if runtime.store.database_path != missions.database_path:
            raise ValueError("mission and task stores must share the same database")
        if orchestration.missions is not missions or orchestration.runtime is not runtime:
            raise ValueError("orchestration must use the exact configured stores")
        if not all(callable(x) for x in (resolve_task_definition, authorize_execution, policy_check)):
            raise TypeError("trusted task resolver, authorization, and policy callbacks are required")
        self.remediation, self.missions, self.runtime = remediation, missions, runtime
        self.orchestration = orchestration
        self._resolve = resolve_task_definition
        self._authorize = authorize_execution
        self._policy = policy_check

    @staticmethod
    def _require(callback: Callable, args: tuple, message: str) -> None:
        try:
            result = callback(*args)
        except Exception as exc:
            raise PermissionError(message) from exc
        if result is not True:
            raise PermissionError(message)

    @staticmethod
    def _definition(value: Any, specialist: str) -> dict:
        if not isinstance(value, dict) or set(value) - {"name", "steps", "agent_execution_spec_id"}:
            raise ValueError("trusted remediation resolver returned an invalid definition")
        name, steps = value.get("name"), value.get("steps")
        spec_id = value.get("agent_execution_spec_id")
        if not isinstance(name, str) or not name.startswith(f"agent-{specialist}-") or len(name) > 100:
            raise ValueError("task name must bind the assigned specialist")
        if (not isinstance(steps, list) or len(steps) != 1
                or not isinstance(steps[0], dict)
                or steps[0].get("action") != "emit"
                or steps[0].get("requires_approval") is not True):
            raise ValueError("remediation tasks require one approval-gated emit step")
        if spec_id is not None and (not isinstance(spec_id, str) or not spec_id.strip() or len(spec_id) > 200):
            raise ValueError("execution specification identity is invalid")
        return {"name": name.strip(), "steps": steps, "agent_execution_spec_id": spec_id}

    def prepare_approved(
        self, *, actor_id: str, proposal_id: str,
    ) -> dict:
        proposal = self.remediation.get(
            owner_id=actor_id, actor_id=actor_id, proposal_id=proposal_id,
        )
        decision = proposal["decision"]
        if decision is None or decision["decision"] != "approved":
            raise PermissionError("an independently approved remediation proposal is required")
        mission_id, subtask_id = proposal["mission_id"], proposal["subtask_id"]
        self._require(
            self._authorize, (actor_id, mission_id, "mission:remediation:execute"),
            "mission remediation execution is not authorized",
        )
        snapshot_record = self.remediation.evidence.get(
            actor_id=actor_id, snapshot_id=proposal["snapshot_id"],
        )
        if snapshot_record["snapshot_sha256"] != proposal["snapshot_sha256"]:
            raise MissionRemediationExecutionError("proposal evidence digest mismatch")
        mission = self.missions.get(mission_id=mission_id, owner_id=actor_id)
        if mission.status != "active":
            raise MissionRemediationExecutionError("mission is not active")
        subtasks = self.missions.list_subtasks(mission_id=mission_id, owner_id=actor_id)
        target = next((x for x in subtasks if x["subtask_id"] == subtask_id), None)
        if target is None or target["executor_agent_id"] != proposal["assigned_specialist"]:
            raise MissionRemediationExecutionError("mission specialist assignment changed")
        # A lost response after task linkage is safely replayable only when
        # the exact proposal-derived task is still the current subtask link.
        links = self.missions.list_task_links(mission_id=mission_id, owner_id=actor_id)
        existing_link = next((x for x in links if x["subtask_id"] == subtask_id), None)
        linked_replay = (
            target["state"] == "running" and existing_link is not None
            and target["source_task_id"] == existing_link["task_id"]
            and mission.version == proposal["mission_version"] + 1
        )
        if mission.version != proposal["mission_version"] and not linked_replay:
            raise MissionRemediationExecutionError("approved proposal is stale")
        # Failed running subtasks need a separately audited state transition
        # before a replacement task can be linked.
        if target["state"] not in {"pending", "needs_work", "running"} or (
            target["state"] == "running" and not linked_replay
        ):
            raise MissionRemediationExecutionError("subtask is not in a remediable linkage state")
        if any(
            next((x["state"] for x in subtasks if x["subtask_id"] == dep), None) != "succeeded"
            for dep in target["dependencies"]
        ):
            raise MissionRemediationExecutionError("subtask dependencies are not complete")
        projection = self.orchestration.report(actor_id=actor_id, mission_id=mission_id)
        if projection["mission_status"] != "active":
            raise MissionRemediationExecutionError("mission is not active")
        specialist = proposal["assigned_specialist"]
        if not isinstance(specialist, str) or not _SPECIALIST.fullmatch(specialist):
            raise MissionRemediationExecutionError("assigned specialist identity is invalid")
        self._require(
            self._policy,
            (actor_id, mission_id, subtask_id, specialist, proposal_id, decision["decision_id"]),
            "fresh remediation execution policy denied or unavailable",
        )
        try:
            resolved = self._resolve(
                specialist, tuple(target["acceptance_criteria"]), proposal["category"],
            )
            envelope = self._definition(resolved, specialist)
        except Exception as exc:
            raise MissionRemediationExecutionError("trusted specialist task definition is unavailable") from exc
        key = "remediate-" + hashlib.sha256(
            f"mission-remediation:{actor_id}:{proposal_id}:{decision['decision_id']}".encode()
        ).hexdigest()
        task = self.runtime.enqueue(
            actor_id=actor_id, idempotency_key=key,
            name=envelope["name"], steps=envelope["steps"],
            agent_execution_spec_id=envelope["agent_execution_spec_id"],
        )
        if task.owner_id != actor_id:
            raise MissionRemediationExecutionError("materialized task owner does not match mission owner")
        if linked_replay:
            if existing_link["task_id"] != task.task_id:
                raise MissionRemediationExecutionError("existing task link does not match proposal idempotency")
        else:
            if task.state != "queued":
                raise MissionRemediationExecutionError("newly materialized task is not queued")
            self.missions.link_task(
                mission_id=mission_id, owner_id=actor_id,
                subtask_id=subtask_id, task_id=task.task_id,
            )
        latest = self.missions.get(mission_id=mission_id, owner_id=actor_id)
        return {
            "proposal_id": proposal_id, "decision_id": decision["decision_id"],
            "mission_id": mission_id, "subtask_id": subtask_id,
            "specialist": specialist, "task_id": task.task_id,
            "task_state": task.state, "mission_version": latest.version,
            "task_approved": False, "task_executed": False,
            "mission_accepted": False,
        }
