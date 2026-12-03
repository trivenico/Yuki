"""Model-assisted planning adapter for Yuki's bounded delegation coordinator.

The model proposes task structure and capability labels only. The trusted
coordinator performs capability routing, authorization, dependency validation,
durable plan creation, and dispatch. Model output cannot request permissions
or waive approval requirements.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Callable, Iterable

from automation.agent_coordinator import (
    AgentPlan,
    SpecialistAgentCoordinator,
    SubtaskSpec,
)


class AdaptiveDelegationPlanner:
    """Turn a user goal into a validated, approval-gated coordinator plan."""

    def __init__(
        self,
        coordinator: SpecialistAgentCoordinator,
        *,
        build_plan: Callable[[str], Iterable[SubtaskSpec]],
        max_goal_chars: int = 8_000,
    ) -> None:
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not callable(build_plan):
            raise TypeError("build_plan must be callable")
        if type(max_goal_chars) is not int or not 1 <= max_goal_chars <= 32_000:
            raise ValueError("max_goal_chars must be between 1 and 32000")
        self.coordinator = coordinator
        self.build_plan = build_plan
        self.max_goal_chars = max_goal_chars

    def plan_and_dispatch(
        self,
        *,
        actor_id: str,
        goal: str,
        idempotency_key: str,
    ) -> AgentPlan:
        """Build, constrain, validate, persist and dispatch a bounded task DAG.

        The planner may choose descriptions, capabilities, and dependencies.
        It cannot lower approval requirements or attach permission claims.
        Actual execution still occurs in the registered workers.
        """
        if not isinstance(goal, str) or not goal.strip() or len(goal) > self.max_goal_chars or "\x00" in goal:
            raise ValueError("goal must be non-empty bounded text")
        proposed = self.build_plan(goal.strip())
        if isinstance(proposed, (str, bytes)):
            raise ValueError("planner must return SubtaskSpec values, not text")
        try:
            proposed_items = tuple(proposed)
        except TypeError as exc:
            raise ValueError("planner output must be an iterable of SubtaskSpec values") from exc
        if not proposed_items:
            raise ValueError("planner returned an empty task plan")
        constrained = []
        for item in proposed_items:
            if not isinstance(item, SubtaskSpec):
                raise ValueError("planner output contains a non-SubtaskSpec value")
            # Permissions are supplied by trusted application policy, not an LLM.
            # Every generated task requires approval until a separate policy
            # explicitly authorizes a narrower approval mode.
            constrained.append(replace(
                item,
                required_permissions=(),
                requires_approval=True,
            ))
        plan = self.coordinator.submit(
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            subtasks=tuple(constrained),
        )
        return self.coordinator.advance(actor_id=actor_id, plan_id=plan.plan_id)
