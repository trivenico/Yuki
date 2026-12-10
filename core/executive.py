"""Deterministic executive proposal layer for Yuki.

This layer translates a bounded goal into an inspectable DAG and discovers
catalog candidates. Catalog entries are descriptive, not executable; this
module never registers, approves, submits, or dispatches specialist work.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any

from automation.capability_catalog import search_capabilities
from core.planner import PlanTask, Planner


@dataclass(frozen=True)
class ExecutiveTaskProposal:
    task: PlanTask
    candidate_capabilities: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class ExecutiveProposal:
    request_digest: str
    proposal_digest: str
    goal: str
    tasks: tuple[ExecutiveTaskProposal, ...]
    dispatchable: bool = False
    activation_state: str = "proposal_only"


class ExecutivePlanner:
    """Build a bounded, read-only proposal using Yuki's existing planner/catalog."""

    def __init__(self, *, planner: Planner | None = None, max_candidates: int = 3):
        if type(max_candidates) is not int or not 1 <= max_candidates <= 5:
            raise ValueError("max_candidates must be between 1 and 5.")
        self.planner = planner or Planner(max_steps=5, max_goal_chars=2000)
        self.max_candidates = max_candidates

    @staticmethod
    def _proposal_digest(goal: str, tasks: tuple[ExecutiveTaskProposal, ...]) -> str:
        """Bind the exact executable task semantics, not catalog hints, to the goal."""
        payload = {
            "schema": "yuki.capability-plan-proposal.v1",
            "goal": goal,
            "tasks": [
                {
                    "task_id": item.task.task_id,
                    "description": item.task.description,
                    "required_capabilities": list(item.task.required_capabilities),
                    "depends_on": list(item.task.depends_on),
                    "requires_approval": item.task.requires_approval,
                }
                for item in tasks
            ],
        }
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def propose(self, goal: str) -> ExecutiveProposal:
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 2000:
            raise ValueError("goal must be non-empty bounded text.")
        normalized_goal = goal.strip()
        tasks = self.planner.decompose(normalized_goal)
        proposals = []
        for task in tasks:
            query = " ".join((task.description, *task.required_capabilities))
            matches = search_capabilities(query, limit=self.max_candidates)
            candidates = tuple({
                "capability_id": item.capability_id,
                "name": item.name,
                "domain": item.domain,
                "status": item.status,
                "execution_mode": item.execution_mode,
                "approval_required": item.approval_required,
                "dispatchable": False,
            } for item in matches)
            proposals.append(ExecutiveTaskProposal(task, candidates))
        proposal_tasks = tuple(proposals)
        digest = hashlib.sha256(normalized_goal.encode("utf-8")).hexdigest()
        return ExecutiveProposal(
            request_digest=digest,
            proposal_digest=self._proposal_digest(normalized_goal, proposal_tasks),
            goal=normalized_goal,
            tasks=proposal_tasks,
        )

    def submit_proposal(self, proposal: ExecutiveProposal, *, coordinator, actor_id: str, idempotency_key: str):
        """Persist a reviewed proposal as a coordinator plan; never dispatch it.

        The coordinator performs its own current authorization and capability
        routing. Catalog candidate metadata is deliberately ignored.
        """
        from automation.agent_coordinator import SpecialistAgentCoordinator, SubtaskSpec

        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator.")
        if not isinstance(proposal, ExecutiveProposal):
            raise TypeError("proposal must be an ExecutiveProposal.")
        if (
            not isinstance(proposal.goal, str)
            or not proposal.goal.strip()
            or len(proposal.goal) > 2000
            or proposal.goal != proposal.goal.strip()
            or proposal.request_digest != hashlib.sha256(proposal.goal.encode("utf-8")).hexdigest()
            or not isinstance(proposal.proposal_digest, str)
            or len(proposal.proposal_digest) != 64
            or any(char not in "0123456789abcdef" for char in proposal.proposal_digest)
            or proposal.dispatchable is not False
            or proposal.activation_state != "proposal_only"
            or not isinstance(proposal.tasks, tuple)
        ):
            raise ValueError("executive proposal integrity check failed.")
        tasks = tuple(item.task for item in proposal.tasks if isinstance(item, ExecutiveTaskProposal))
        if len(tasks) != len(proposal.tasks):
            raise ValueError("executive proposal contains an invalid task.")
        tasks = Planner.validate_tasks(tasks, max_steps=self.planner.max_steps)
        if proposal.proposal_digest != self._proposal_digest(proposal.goal, proposal.tasks):
            raise ValueError("executive proposal task digest mismatch.")
        specs = tuple(
            SubtaskSpec(
                subtask_id=task.task_id,
                description=task.description,
                required_capabilities=task.required_capabilities,
                depends_on=task.depends_on,
                requires_approval=task.requires_approval,
            )
            for task in tasks
        )
        return coordinator.submit(
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            subtasks=specs,
        )

    def approve_proposal(
        self, proposal: ExecutiveProposal, *, coordinator,
        actor_id: str, plan_id: str, max_dispatch: int | None = None,
    ):
        """Approve and dispatch only the exact coordinator plan compiled from a proposal.

        This is the explicit activation boundary: coordinator read authorization
        verifies ownership, the persisted plan is compared field-for-field with
        the proposal, and coordinator.advance performs the separate
        agent:dispatch authorization before creating runtime tasks.
        """
        from automation.agent_coordinator import SpecialistAgentCoordinator

        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator.")
        if not isinstance(proposal, ExecutiveProposal):
            raise TypeError("proposal must be an ExecutiveProposal.")
        if (
            not isinstance(proposal.goal, str)
            or not proposal.goal.strip()
            or len(proposal.goal) > 2000
            or proposal.goal != proposal.goal.strip()
            or proposal.request_digest != hashlib.sha256(proposal.goal.encode("utf-8")).hexdigest()
            or not isinstance(proposal.proposal_digest, str)
            or len(proposal.proposal_digest) != 64
            or any(char not in "0123456789abcdef" for char in proposal.proposal_digest)
            or proposal.dispatchable is not False
            or proposal.activation_state != "proposal_only"
            or not isinstance(proposal.tasks, tuple)
        ):
            raise ValueError("executive proposal integrity check failed.")
        tasks = tuple(item.task for item in proposal.tasks if isinstance(item, ExecutiveTaskProposal))
        if len(tasks) != len(proposal.tasks):
            raise ValueError("executive proposal contains an invalid task.")
        tasks = Planner.validate_tasks(tasks, max_steps=self.planner.max_steps)
        if proposal.proposal_digest != self._proposal_digest(proposal.goal, proposal.tasks):
            raise ValueError("executive proposal task digest mismatch.")

        # get_plan enforces coordinator authorization and persisted owner scope.
        persisted = coordinator.get_plan(actor_id=actor_id, plan_id=plan_id)
        expected = {
            task.task_id: (
                task.description.strip(), tuple(sorted(task.required_capabilities)),
                tuple(sorted(task.depends_on)), task.requires_approval,
            )
            for task in tasks
        }
        actual = {
            item.subtask_id: (
                item.description, tuple(sorted(item.required_capabilities)),
                tuple(sorted(item.depends_on)), item.requires_approval,
            )
            for item in persisted.subtasks
        }
        if actual != expected:
            raise ValueError("persisted coordinator plan does not match approved proposal.")

        # Dispatch permission is the explicit approval; no candidate metadata
        # is consulted and the coordinator revalidates its live registry.
        return coordinator.advance(
            actor_id=actor_id, plan_id=plan_id,
            max_dispatch=coordinator.max_subtasks if max_dispatch is None else max_dispatch,
        )

