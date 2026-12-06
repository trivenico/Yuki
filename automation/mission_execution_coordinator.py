"""Bounded coordinator that materializes ready mission subtasks as queued tasks.

This coordinator does not approve, claim, execute, retry, or complete tasks.
The host supplies trusted task-definition resolution and a fresh policy gate.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Callable

from automation.agent_execution_spec import AgentExecutionSpec
from automation.mission_orchestration import MissionOrchestrationService
from automation.mission_store import MissionStore
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.task_runtime import TaskRuntime

_MAX_BATCH = 20
_SPECIALIST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")


class MissionCoordinationError(RuntimeError):
    """A trusted mission task could not be safely materialized."""


class MissionExecutionCoordinator:
    """Create idempotent, queued workflow tasks for currently ready subtasks."""

    def __init__(
        self,
        missions: MissionStore,
        runtime: TaskRuntime,
        orchestration: MissionOrchestrationService,
        *,
        resolve_task_definition: Callable[[str, tuple[str, ...]], Any],
        authorize_coordination: Callable[[str, str, str], bool],
        policy_check: Callable[[str, str, str, str], bool],
        specialist_coordinator: SpecialistAgentCoordinator | None = None,
    ):
        if not isinstance(missions, MissionStore) or not isinstance(runtime, TaskRuntime):
            raise TypeError("concrete MissionStore and TaskRuntime dependencies are required")
        if not isinstance(orchestration, MissionOrchestrationService):
            raise TypeError("a MissionOrchestrationService is required")
        if missions.database_path != runtime.store.database_path:
            raise ValueError("mission and task stores must share the same database")
        if orchestration.missions is not missions or orchestration.runtime is not runtime:
            raise ValueError("orchestration service must use the exact configured stores")
        for callback in (resolve_task_definition, authorize_coordination, policy_check):
            if not callable(callback):
                raise TypeError("trusted task resolver and authorization/policy callbacks are required")
        self.missions = missions
        self.runtime = runtime
        self.orchestration = orchestration
        if specialist_coordinator is not None and not isinstance(specialist_coordinator, SpecialistAgentCoordinator):
            raise TypeError("specialist_coordinator must be a SpecialistAgentCoordinator")
        self.specialist_coordinator = specialist_coordinator
        self._resolve = resolve_task_definition
        self._authorize = authorize_coordination
        self._policy = policy_check

    @staticmethod
    def _decision(callback: Callable, args: tuple[str, ...], message: str) -> None:
        try:
            allowed = callback(*args)
        except Exception as exc:
            raise PermissionError(message) from exc
        if allowed is not True:
            raise PermissionError(message)

    @staticmethod
    def _definition(value: Any, specialist: str) -> dict[str, Any]:
        if not isinstance(value, dict) or set(value) - {"name", "steps", "agent_execution_spec_id"}:
            raise ValueError("trusted task resolver returned an invalid definition envelope")
        name, steps = value.get("name"), value.get("steps")
        spec_id = value.get("agent_execution_spec_id")
        if (
            not isinstance(name, str) or not name.startswith(f"agent-{specialist}-")
            or len(name) > 100 or not name.strip()
        ):
            raise ValueError("trusted task name must bind the exact assigned specialist")
        if (
            not isinstance(steps, list) or len(steps) != 1
            or not isinstance(steps[0], dict)
            or steps[0].get("action") != "emit"
            or steps[0].get("requires_approval") is not True
        ):
            raise ValueError("specialist tasks require one approval-gated emit step")
        if spec_id is not None and (
            not isinstance(spec_id, str) or not spec_id.strip() or len(spec_id) > 200
        ):
            raise ValueError("trusted execution specification identity is invalid")
        return {"name": name.strip(), "steps": steps, "agent_execution_spec_id": spec_id}

    def prepare_ready(
        self, *, actor_id: str, mission_id: str, limit: int = 10,
    ) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= _MAX_BATCH:
            raise ValueError("limit must be between 1 and 20")
        mission = self.missions.get(mission_id=mission_id, owner_id=actor_id)
        self._decision(
            self._authorize, (actor_id, mission_id, "mission:coordinate"),
            "mission coordination is not authorized",
        )
        prepared: list[dict[str, str]] = []
        skipped: list[dict[str, Any]] = []
        capability_registry = None
        if any(item.get("required_capabilities") for item in mission.plan["subtasks"]):
            if self.specialist_coordinator is None:
                raise MissionCoordinationError("explicit specialist capability requirements need a configured trusted registry")
            try:
                capability_registry = {
                    item["agent_id"]: item
                    for item in self.specialist_coordinator.list_agents(actor_id=actor_id)
                }
            except Exception as exc:
                raise MissionCoordinationError("specialist capability registry is unavailable or unauthorized") from exc
        plan_by_subtask = {item["subtask_id"]: item for item in mission.plan["subtasks"]}
        # Re-read canonical readiness before every materialization so a prior
        # task link or concurrent dependency completion cannot stale this batch.
        for _ in range(limit):
            projection = self.orchestration.report(actor_id=actor_id, mission_id=mission_id)
            if projection["mission_status"] != "active":
                break
            ready = projection["ready_subtasks"]
            if not ready:
                break
            subtask_id = ready[0]
            subtask = next(row for row in projection["subtasks"] if row["subtask_id"] == subtask_id)
            specialist = subtask["assigned_specialist"]
            if not isinstance(specialist, str) or not _SPECIALIST.fullmatch(specialist):
                skipped.append({"subtask_id": subtask_id, "reason": "invalid_specialist_assignment"})
                break
            required = tuple(plan_by_subtask[subtask_id].get("required_capabilities", ()))
            registry_revision = None
            if required:
                if self.specialist_coordinator is None:
                    raise MissionCoordinationError("specialist capability registry is not configured")
                try:
                    snapshot = self.specialist_coordinator.capability_snapshot(actor_id=actor_id)
                except Exception as exc:
                    raise MissionCoordinationError("specialist capability registry is unavailable or unauthorized") from exc
                registry_revision = snapshot["revision"]
                capability_registry = {
                    item["agent_id"]: item for item in snapshot["agents"]
                }
                registered = capability_registry.get(specialist)
                declared = set(registered["capabilities"]) if registered and registered["enabled"] else set()
                missing = sorted(set(required) - declared)
                if registered is None or not registered["enabled"]:
                    skipped.append({
                        "subtask_id": subtask_id,
                        "reason": "specialist_unavailable",
                        "required_capabilities": list(required),
                        "registry_revision": registry_revision,
                    })
                    break
                if missing:
                    skipped.append({
                        "subtask_id": subtask_id,
                        "reason": "capability_requirements_not_met",
                        "missing_capabilities": missing,
                        "registry_revision": registry_revision,
                    })
                    break
            self._decision(
                self._policy, (actor_id, mission_id, subtask_id, specialist),
                "mission task policy denied or unavailable",
            )
            try:
                subtask_records = self.missions.list_subtasks(
                    mission_id=mission_id, owner_id=actor_id
                )
                assigned = next(
                    row for row in subtask_records if row["subtask_id"] == subtask_id
                )
                envelope = self._definition(
                    self._resolve(specialist, tuple(assigned["acceptance_criteria"])),
                    specialist,
                )
                if required:
                    spec_id = envelope["agent_execution_spec_id"]
                    resolver = self.runtime.execution_spec_resolver
                    if not isinstance(spec_id, str) or resolver is None:
                        raise MissionCoordinationError(
                            "capability-constrained mission tasks require a trusted execution specification"
                        )
                    try:
                        execution_spec = resolver(spec_id)
                    except Exception as exc:
                        raise MissionCoordinationError(
                            "trusted execution specification is unavailable"
                        ) from exc
                    if (
                        not isinstance(execution_spec, AgentExecutionSpec)
                        or execution_spec.spec_id != spec_id
                        or not set(required).issubset(set(execution_spec.capabilities))
                    ):
                        raise MissionCoordinationError(
                            "trusted execution specification does not declare every required capability"
                        )
            except Exception as exc:
                if isinstance(exc, MissionCoordinationError):
                    raise
                raise MissionCoordinationError("trusted specialist task definition is unavailable") from exc
            if registry_revision is not None:
                try:
                    current_revision = self.specialist_coordinator.registry_revision(actor_id=actor_id)
                except Exception as exc:
                    raise MissionCoordinationError("specialist registry revision is unavailable") from exc
                if current_revision != registry_revision:
                    skipped.append({
                        "subtask_id": subtask_id,
                        "reason": "specialist_registry_changed_during_preparation",
                        "validated_registry_revision": registry_revision,
                        "current_registry_revision": current_revision,
                    })
                    break
            key_material = f"mission-task:{actor_id}:{mission_id}:{subtask_id}"
            idempotency_key = "mission-" + hashlib.sha256(key_material.encode("utf-8")).hexdigest()
            task = self.runtime.enqueue(
                actor_id=actor_id,
                idempotency_key=idempotency_key,
                name=envelope["name"],
                steps=envelope["steps"],
                agent_execution_spec_id=envelope["agent_execution_spec_id"],
            )
            if task.owner_id != actor_id or task.state != "queued":
                raise MissionCoordinationError("materialized task is not in the expected owner-scoped queued state")
            self.missions.link_task(
                mission_id=mission_id, owner_id=actor_id,
                subtask_id=subtask_id, task_id=task.task_id,
            )
            prepared.append({
                "subtask_id": subtask_id,
                "specialist": specialist,
                "task_id": task.task_id,
                "task_state": task.state,
                "registry_revision": registry_revision,
            })rdinator that materializes ready mission subtasks as queued tasks.

This coordinator does not approve, claim, execute, retry, or complete tasks.
The host supplies trusted task-definition resolution and a fresh policy gate.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Callable

from automation.mission_orchestration import MissionOrchestrationService
from automation.mission_store import MissionStore
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.task_runtime import TaskRuntime

_MAX_BATCH = 20
_SPECIALIST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")


class MissionCoordinationError(RuntimeError):
    """A trusted mission task could not be safely materialized."""


class MissionExecutionCoordinator:
    """Create idempotent, queued workflow tasks for currently ready subtasks."""

    def __init__(
        self,
        missions: MissionStore,
        runtime: TaskRuntime,
        orchestration: MissionOrchestrationService,
        *,
        resolve_task_definition: Callable[[str, tuple[str, ...]], Any],
        authorize_coordination: Callable[[str, str, str], bool],
        policy_check: Callable[[str, str, str, str], bool],
        specialist_coordinator: SpecialistAgentCoordinator | None = None,
    ):
        if not isinstance(missions, MissionStore) or not isinstance(runtime, TaskRuntime):
            raise TypeError("concrete MissionStore and TaskRuntime dependencies are required")
        if not isinstance(orchestration, MissionOrchestrationService):
            raise TypeError("a MissionOrchestrationService is required")
        if missions.database_path != runtime.store.database_path:
            raise ValueError("mission and task stores must share the same database")
        if orchestration.missions is not missions or orchestration.runtime is not runtime:
            raise ValueError("orchestration service must use the exact configured stores")
        for callback in (resolve_task_definition, authorize_coordination, policy_check):
            if not callable(callback):
                raise TypeError("trusted task resolver and authorization/policy callbacks are required")
        self.missions = missions
        self.runtime = runtime
        self.orchestration = orchestration
        if specialist_coordinator is not None and not isinstance(specialist_coordinator, SpecialistAgentCoordinator):
            raise TypeError("specialist_coordinator must be a SpecialistAgentCoordinator")
        self.specialist_coordinator = specialist_coordinator
        self._resolve = resolve_task_definition
        self._authorize = authorize_coordination
        self._policy = policy_check

    @staticmethod
    def _decision(callback: Callable, args: tuple[str, ...], message: str) -> None:
        try:
            allowed = callback(*args)
        except Exception as exc:
            raise PermissionError(message) from exc
        if allowed is not True:
            raise PermissionError(message)

    @staticmethod
    def _definition(value: Any, specialist: str) -> dict[str, Any]:
        if not isinstance(value, dict) or set(value) - {"name", "steps", "agent_execution_spec_id"}:
            raise ValueError("trusted task resolver returned an invalid definition envelope")
        name, steps = value.get("name"), value.get("steps")
        spec_id = value.get("agent_execution_spec_id")
        if (
            not isinstance(name, str) or not name.startswith(f"agent-{specialist}-")
            or len(name) > 100 or not name.strip()
        ):
            raise ValueError("trusted task name must bind the exact assigned specialist")
        if (
            not isinstance(steps, list) or len(steps) != 1
            or not isinstance(steps[0], dict)
            or steps[0].get("action") != "emit"
            or steps[0].get("requires_approval") is not True
        ):
            raise ValueError("specialist tasks require one approval-gated emit step")
        if spec_id is not None and (
            not isinstance(spec_id, str) or not spec_id.strip() or len(spec_id) > 200
        ):
            raise ValueError("trusted execution specification identity is invalid")
        return {"name": name.strip(), "steps": steps, "agent_execution_spec_id": spec_id}

    def prepare_ready(
        self, *, actor_id: str, mission_id: str, limit: int = 10,
    ) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= _MAX_BATCH:
            raise ValueError("limit must be between 1 and 20")
        mission = self.missions.get(mission_id=mission_id, owner_id=actor_id)
        self._decision(
            self._authorize, (actor_id, mission_id, "mission:coordinate"),
            "mission coordination is not authorized",
        )
        prepared: list[dict[str, str]] = []
        skipped: list[dict[str, Any]] = []
        capability_registry = None
        if any(item.get("required_capabilities") for item in mission.plan["subtasks"]):
            if self.specialist_coordinator is None:
                raise MissionCoordinationError("explicit specialist capability requirements need a configured trusted registry")
            try:
                capability_registry = {
                    item["agent_id"]: item
                    for item in self.specialist_coordinator.list_agents(actor_id=actor_id)
                }
            except Exception as exc:
                raise MissionCoordinationError("specialist capability registry is unavailable or unauthorized") from exc
        plan_by_subtask = {item["subtask_id"]: item for item in mission.plan["subtasks"]}
        # Re-read canonical readiness before every materialization so a prior
        # task link or concurrent dependency completion cannot stale this batch.
        for _ in range(limit):
            projection = self.orchestration.report(actor_id=actor_id, mission_id=mission_id)
            if projection["mission_status"] != "active":
                break
            ready = projection["ready_subtasks"]
            if not ready:
                break
            subtask_id = ready[0]
            subtask = next(row for row in projection["subtasks"] if row["subtask_id"] == subtask_id)
            specialist = subtask["assigned_specialist"]
            if not isinstance(specialist, str) or not _SPECIALIST.fullmatch(specialist):
                skipped.append({"subtask_id": subtask_id, "reason": "invalid_specialist_assignment"})
                break
            required = tuple(plan_by_subtask[subtask_id].get("required_capabilities", ()))
            snapshot_context = (
                self.specialist_coordinator.capability_snapshot(actor_id=actor_id)
                if required else nullcontext(None)
            )
            try:
                with snapshot_context as snapshot:
                    if required:
                        capability_registry = {
                            item["agent_id"]: item for item in snapshot["agents"]
                        }
                        registered = capability_registry.get(specialist)
                        declared = set(registered["capabilities"]) if registered and registered["enabled"] else set()
                        missing = sorted(set(required) - declared)
                        if registered is None or not registered["enabled"]:
                            skipped.append({
                                "subtask_id": subtask_id,
                                "reason": "specialist_unavailable",
                                "required_capabilities": list(required),
                            })
                            break
                        if missing:
                            skipped.append({
                                "subtask_id": subtask_id,
                                "reason": "capability_requirements_not_met",
                                "missing_capabilities": missing,
                            })
                            break
                    self._decision(
                        self._policy, (actor_id, mission_id, subtask_id, specialist),
                        "mission task policy denied or unavailable",
                    )
                    try:
                        subtask_records = self.missions.list_subtasks(
                            mission_id=mission_id, owner_id=actor_id
                        )
                        assigned = next(
                            row for row in subtask_records if row["subtask_id"] == subtask_id
                        )
                        envelope = self._definition(
                            self._resolve(specialist, tuple(assigned["acceptance_criteria"])),
                            specialist,
                        )
                    except Exception as exc:
                        raise MissionCoordinationError("trusted specialist task definition is unavailable") from exc
                    key_material = f"mission-task:{actor_id}:{mission_id}:{subtask_id}"
                    idempotency_key = "mission-" + hashlib.sha256(key_material.encode("utf-8")).hexdigest()
                    task = self.runtime.enqueue(
                        actor_id=actor_id,
                        idempotency_key=idempotency_key,
                        name=envelope["name"],
                        steps=envelope["steps"],
                        agent_execution_spec_id=envelope["agent_execution_spec_id"],
                    )
                    if task.owner_id != actor_id or task.state != "queued":
                        raise MissionCoordinationError("materialized task is not in the expected owner-scoped queued state")
                    self.missions.link_task(
                        mission_id=mission_id, owner_id=actor_id,
                        subtask_id=subtask_id, task_id=task.task_id,
                    )
                    prepared.append({
                        "subtask_id": subtask_id,
                        "specialist": specialist,
                        "task_id": task.task_id,
                        "task_state": task.state,
                    })
            except PermissionError as exc:
                raise MissionCoordinationError("specialist capability registry is unauthorized") from exc
            except Exception as exc:
                if isinstance(exc, MissionCoordinationError):
                    raise
                raise MissionCoordinationError("specialist capability snapshot or task preparation failed") from exc
        latest = self.orchestration.report(actor_id=actor_id, mission_id=mission_id)
        return {
            "mission_id": mission_id,
            "prepared": prepared,
            "skipped": skipped,
            "remaining_ready_subtasks": latest["ready_subtasks"],
            "mission_version": latest["mission_version"],
            "tasks_created": len(prepared),
            "tasks_approved": 0,
            "tasks_executed": 0,
            "automatic_approval": False,
            "execution_started": False,
        }
