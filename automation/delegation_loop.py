"""Bounded JARVIS-to-specialist delegation loop.

The loop advances dependency-ready plans and runs already-approved specialist
tasks. It never approves tasks, grants permissions, or activates artifacts.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from automation.agent_coordinator import AgentPlan, SpecialistAgentCoordinator


@dataclass(frozen=True, slots=True)
class DelegationLoopResult:
    plan: AgentPlan
    iterations: int
    tasks_completed_this_run: int
    stop_reason: Literal[
        "all_tasks_verified", "all_tasks_succeeded_unverified", "finished_with_errors",
        "awaiting_approval", "awaiting_evidence_verification",
        "awaiting_independent_review", "no_progress", "iteration_limit",
    ]


class DelegationLoop:
    """Drive a durable specialist plan through bounded advance/execute cycles."""

    def __init__(self, coordinator: SpecialistAgentCoordinator, worker) -> None:
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not callable(getattr(worker, "run_concurrently", None)):
            raise TypeError("worker must expose run_concurrently()")
        self.coordinator = coordinator
        self.worker = worker

    @staticmethod
    def _awaiting_evidence_verification(plan: AgentPlan) -> bool:
        return any(
            item.status == "succeeded" and item.acceptance_criteria
            and item.verification_status in {"unverified", "inconclusive"}
            for item in plan.subtasks
        )

    @staticmethod
    def _awaiting_independent_review(plan: AgentPlan) -> bool:
        return any(
            item.status == "succeeded" and item.acceptance_criteria
            and item.verification_status == "verified"
            and item.semantic_review_status == "pending"
            for item in plan.subtasks
        )

    @staticmethod
    def _terminal(plan: AgentPlan) -> bool:
        if not plan.subtasks or any(
            item.status not in {"succeeded", "failed", "cancelled", "blocked"}
            for item in plan.subtasks
        ):
            return False
        return not DelegationLoop._awaiting_evidence_verification(plan) and not DelegationLoop._awaiting_independent_review(plan)

    @staticmethod
    def _terminal_reason(plan: AgentPlan) -> str:
        if all(item.status == "succeeded" for item in plan.subtasks):
            if any(
                item.acceptance_criteria and item.verification_status == "failed"
                for item in plan.subtasks
            ):
                return "finished_with_errors"
            if any(
                item.acceptance_criteria and item.verification_status in {"unverified", "inconclusive"}
                for item in plan.subtasks
            ):
                return "awaiting_evidence_verification"
            if any(
                item.acceptance_criteria and item.semantic_review_status in {"failed", "inconclusive", "evidence_insufficient"}
                for item in plan.subtasks
            ):
                return "finished_with_errors"
            if any(
                item.acceptance_criteria and item.semantic_review_status == "pending"
                for item in plan.subtasks
            ):
                return "awaiting_independent_review"
            if any(not item.acceptance_criteria for item in plan.subtasks):
                return "all_tasks_succeeded_unverified"
            return "all_tasks_verified"
        return "finished_with_errors"

    @staticmethod
    def _awaiting_approval(plan: AgentPlan) -> bool:
        return any(
            item.status in {"awaiting_approval", "pending_approval", "waiting_approval"}
            or (item.status == "queued" and item.requires_approval and item.task_id is not None)
            for item in plan.subtasks
        )

    def run(
        self, *, actor_id: str, plan_id: str,
        max_iterations: int = 4, max_workers: int = 2, max_tasks: int = 8,
    ) -> DelegationLoopResult:
        """Advance, execute eligible work, and reconcile; never approve work.

        The coordinator and worker each enforce their own authorization and
        lease checks. Approval-required tasks remain queued until separately
        approved through TaskRuntime.
        """
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200:
            raise ValueError("actor_id must be bounded non-empty text")
        if not isinstance(plan_id, str) or not plan_id.strip() or len(plan_id) > 100:
            raise ValueError("plan_id must be bounded non-empty text")
        if type(max_iterations) is not int or not 1 <= max_iterations <= 10:
            raise ValueError("max_iterations must be between 1 and 10")
        if type(max_workers) is not int or not 1 <= max_workers <= 8:
            raise ValueError("max_workers must be between 1 and 8")
        if type(max_tasks) is not int or not 1 <= max_tasks <= 32:
            raise ValueError("max_tasks must be between 1 and 32")

        completed = 0
        plan = self.coordinator.get_plan(actor_id=actor_id, plan_id=plan_id)
        for iteration in range(1, max_iterations + 1):
            plan = self.coordinator.advance(actor_id=actor_id, plan_id=plan_id)
            if self._terminal(plan):
                return DelegationLoopResult(plan, iteration, completed, self._terminal_reason(plan))
            if self._awaiting_evidence_verification(plan):
                return DelegationLoopResult(plan, iteration, completed, "awaiting_evidence_verification")
            if self._awaiting_independent_review(plan):
                return DelegationLoopResult(plan, iteration, completed, "awaiting_independent_review")
            if self._awaiting_approval(plan):
                return DelegationLoopResult(plan, iteration, completed, "awaiting_approval")
            # Scope this drain to this plan's exact workflow names. A shared
            # worker must never consume another plan's queued specialist tasks.
            scoped_names = tuple(sorted(
                "agent-" + item.agent_id + "-" + item.subtask_id
                for item in plan.subtasks
            ))
            if not scoped_names:
                return DelegationLoopResult(plan, iteration, completed, "no_progress")
            records = self.worker.run_concurrently(
                max_workers=max_workers, max_tasks=max_tasks,
                allowed_workflow_names=scoped_names,
            )
            completed += sum(1 for record in records if getattr(record, "state", None) == "succeeded")
            refreshed = self.coordinator.advance(actor_id=actor_id, plan_id=plan_id)
            if self._terminal(refreshed):
                return DelegationLoopResult(refreshed, iteration, completed, self._terminal_reason(refreshed))
            if self._awaiting_evidence_verification(refreshed):
                return DelegationLoopResult(refreshed, iteration, completed, "awaiting_evidence_verification")
            if self._awaiting_independent_review(refreshed):
                return DelegationLoopResult(refreshed, iteration, completed, "awaiting_independent_review")
            if self._awaiting_approval(refreshed):
                return DelegationLoopResult(refreshed, iteration, completed, "awaiting_approval")
            if not records:
                return DelegationLoopResult(refreshed, iteration, completed, "no_progress")
            plan = refreshed

        return DelegationLoopResult(plan, max_iterations, completed, "iteration_limit")
