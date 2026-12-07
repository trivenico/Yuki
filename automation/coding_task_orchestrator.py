"""Owner-checked bridge from coding-task plans to specialist orchestration.

This adapter delegates bounded plan steps to the existing coordinator. It never
runs code, applies patches, or grants approval; coordinator authorization and
workflow approval gates remain authoritative.
"""
from __future__ import annotations

from automation.agent_coordinator import (
    AgentPlan, SpecialistAgentCoordinator, SubtaskSpec,
)
from core.coding_tasks import CodingTaskStore


class CodingTaskOrchestrationError(ValueError):
    """A coding task is not ready for specialist planning."""


class CodingTaskOrchestrator:
    """Translate an owner's reviewed task plan into approval-gated specialist work."""

    def __init__(
        self,
        coding_tasks: CodingTaskStore,
        coordinator: SpecialistAgentCoordinator,
        *,
        required_capabilities: tuple[str, ...] = ("coding",),
        required_permissions: tuple[str, ...] = (),
    ):
        if not isinstance(coding_tasks, CodingTaskStore):
            raise TypeError("coding_tasks must be a CodingTaskStore")
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not isinstance(required_capabilities, tuple) or not required_capabilities:
            raise ValueError("required_capabilities must be a non-empty tuple")
        if any(not isinstance(value, str) or not value.strip() for value in required_capabilities):
            raise ValueError("required capabilities must be non-empty strings")
        if not isinstance(required_permissions, tuple):
            raise ValueError("required_permissions must be a tuple")
        self.coding_tasks = coding_tasks
        self.coordinator = coordinator
        self.required_capabilities = tuple(dict.fromkeys(value.strip() for value in required_capabilities))
        self.required_permissions = tuple(dict.fromkeys(value.strip() for value in required_permissions))

    def delegate(self, *, actor_id: str, task_id: str) -> AgentPlan:
        """Create/advance a stable plan for an owner's draft task.

        Task ownership is checked before reading the plan. Stable plan keys make
        retries idempotent; a changed task version creates a distinct plan.
        The coordinator's own plan/dispatch authorization is still required.
        """
        task = self.coding_tasks.get_for_owner(task_id, owner_id=actor_id)
        if task.state != "draft":
            raise CodingTaskOrchestrationError("Only draft coding tasks can be delegated.")
        if not task.plan:
            raise CodingTaskOrchestrationError("Add a coding plan before delegating.")
        if len(task.plan) > 20:
            raise CodingTaskOrchestrationError("A maximum of 20 plan steps can be delegated at once.")

        subtasks = []
        previous = None
        for index, step in enumerate(task.plan, start=1):
            title = step.get("title", "").strip()
            description = step.get("description", "").strip()
            if not title or not description:
                raise CodingTaskOrchestrationError("Every delegated step needs a title and description.")
            subtask_id = f"step-{index:03d}"
            combined = f"Coding goal: {task.goal}\nStep: {title}\nInstructions: {description}"
            subtasks.append(SubtaskSpec(
                subtask_id=subtask_id,
                description=combined[:2000],
                required_capabilities=self.required_capabilities,
                required_permissions=self.required_permissions,
                depends_on=(previous,) if previous else (),
                requires_approval=True,
            ))
            previous = subtask_id

        idempotency_key = f"coding-task:{task.task_id}:version:{task.version}"
        plan = self.coordinator.submit(
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            subtasks=subtasks,
        )
        # Do not dispatch a stale snapshot if the owner edited or cancelled the
        # draft while the coordinator plan was being persisted.
        latest = self.coding_tasks.get_for_owner(task_id, owner_id=actor_id)
        if latest.version != task.version or latest.state != "draft":
            raise CodingTaskOrchestrationError(
                "Coding task changed during delegation; reload and delegate the latest version."
            )
        return self.coordinator.advance(actor_id=actor_id, plan_id=plan.plan_id)
