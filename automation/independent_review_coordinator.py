"""Coordinator boundary for independent-review proposal creation and approval.

This adapter validates current mission and specialist state around the durable
proposal store. It deliberately stops before TaskRuntime task creation/dispatch.
"""
from __future__ import annotations

from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.independent_review_store import (
    IndependentReviewProposal,
    IndependentReviewProposalStore,
    IndependentReviewConflict,
)


class IndependentReviewCoordinator:
    """Bind review proposals to live, owner-scoped mission and registry state."""

    def __init__(
        self,
        coordinator: SpecialistAgentCoordinator,
        store: IndependentReviewProposalStore,
    ) -> None:
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not isinstance(store, IndependentReviewProposalStore):
            raise TypeError("store must be an IndependentReviewProposalStore")
        self.coordinator = coordinator
        self.store = store

    def propose(
        self, *, actor_id: str, plan_id: str, subtask_id: str,
        reviewer_agent_id: str | None = None,
    ) -> IndependentReviewProposal:
        """Propose review only for succeeded work with declared evidence references."""
        plan = self.coordinator.get_plan(actor_id=actor_id, plan_id=plan_id)
        subtask = next((item for item in plan.subtasks if item.subtask_id == subtask_id), None)
        if subtask is None:
            raise KeyError("mission subtask not found")
        if subtask.status != "succeeded" or not subtask.task_id:
            raise IndependentReviewConflict("only succeeded subtasks with an attached task can be reviewed")
        task = self.coordinator.runtime.get(actor_id=actor_id, task_id=subtask.task_id)
        if task.state != "succeeded":
            raise IndependentReviewConflict("authoritative task is not in the succeeded state")
        manifest = tuple(sorted(
            (item.criterion_id, item.evidence_ref, item.expected_sha256, item.acceptance_statement)
            for item in subtask.acceptance_criteria
        ))
        if any(not isinstance(item[3], str) or not item[3].strip() for item in manifest):
            raise IndependentReviewConflict("every criterion needs an owner-approved acceptance statement before semantic review")
        refs = tuple(sorted({item[1] for item in manifest}))
        if not refs:
            raise ValueError("subtask has no declared evidence references for independent review")
        recommendations = self.coordinator.recommend_independent_reviewers(
            actor_id=actor_id, plan_id=plan_id,
        )
        recommendation = next(
            (item for item in recommendations if item["subtask_id"] == subtask_id), None,
        )
        if recommendation is None:
            raise IndependentReviewConflict("subtask is not eligible for independent review")
        candidates = {item["agent_id"] for item in recommendation["candidates"]}
        chosen = reviewer_agent_id or recommendation["recommended_reviewer_id"]
        if not chosen or chosen not in candidates:
            raise ValueError("reviewer must be an eligible independent-review candidate")
        return self.store.create(
            owner_id=actor_id, plan_id=plan_id, subtask_id=subtask_id,
            executor_agent_id=subtask.agent_id, reviewer_agent_id=chosen,
            evidence_refs=refs, evidence_manifest=manifest,
        )

    def approve(
        self, *, actor_id: str, review_id: str,
        expected_digest: str, expected_version: int,
    ) -> IndependentReviewProposal:
        """Approve only while the mission, evidence scope, and reviewer remain eligible."""
        proposal = self.store.get(owner_id=actor_id, review_id=review_id)
        if proposal.evidence_manifest_digest != expected_digest:
            raise IndependentReviewConflict("review evidence scope changed")
        if proposal.version != expected_version:
            raise IndependentReviewConflict("review proposal version changed")

        plan = self.coordinator.get_plan(actor_id=actor_id, plan_id=proposal.plan_id)
        subtask = next(
            (item for item in plan.subtasks if item.subtask_id == proposal.subtask_id), None,
        )
        if subtask is None or subtask.status != "succeeded" or not subtask.task_id:
            raise IndependentReviewConflict("source mission subtask is no longer reviewable")
        task = self.coordinator.runtime.get(actor_id=actor_id, task_id=subtask.task_id)
        if task.state != "succeeded":
            raise IndependentReviewConflict("authoritative task is no longer succeeded")
        if subtask.agent_id != proposal.executor_agent_id:
            raise IndependentReviewConflict("source executor changed")
        current_manifest = tuple(sorted(
            (item.criterion_id, item.evidence_ref, item.expected_sha256, item.acceptance_statement)
            for item in subtask.acceptance_criteria
        ))
        current_refs = tuple(sorted({item[1] for item in current_manifest}))
        if any(not isinstance(item[3], str) or not item[3].strip() for item in current_manifest):
            raise IndependentReviewConflict("source criteria lack owner-approved acceptance statements")
        if current_refs != proposal.evidence_refs or current_manifest != proposal.evidence_manifest:
            raise IndependentReviewConflict("source evidence criteria or expected digests changed")

        agents = {
            item["agent_id"]: item for item in self.coordinator.list_agents(actor_id=actor_id)
        }
        reviewer = agents.get(proposal.reviewer_agent_id)
        if (
            reviewer is None or reviewer["enabled"] is not True
            or not ({"review", "verification"} & set(reviewer["capabilities"]))
            or proposal.reviewer_agent_id == proposal.executor_agent_id
        ):
            raise IndependentReviewConflict("reviewer is no longer enabled and eligible")

        return self.store.approve(
            owner_id=actor_id, review_id=review_id,
            expected_digest=expected_digest, expected_version=expected_version,
        )
