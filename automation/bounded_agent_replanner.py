"""Receipt-gated bounded replanning for delegated agent plans.

A new remediation plan is created only from current, durable rejected receipts.
Verified work is carried to the trusted follow-up builder as read-only context.
The controller never dispatches remediation work; normal approval and coordinator
dispatch gates remain in force.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from typing import Callable, Iterable

from automation.agent_coordinator import AgentPlan, SpecialistAgentCoordinator, SubtaskSpec
from automation.agent_evaluation_evidence import AgentEvaluationEvidenceStore, VerificationReceipt
from automation.agent_plan_evaluator import AgentPlanEvaluator, SubtaskEvaluation


@dataclass(frozen=True)
class ReplanResult:
    source_plan_id: str
    round_number: int
    verified_subtasks: tuple[str, ...]
    rejected_subtasks: tuple[str, ...]
    pending_subtasks: tuple[str, ...]
    followup_plan: AgentPlan | None


class BoundedAgentReplanner:
    """Build approval-gated remediation plans from version-matched evidence."""

    def __init__(
        self,
        coordinator: SpecialistAgentCoordinator,
        evaluator: AgentPlanEvaluator,
        evidence_store: AgentEvaluationEvidenceStore,
        *,
        build_followup: Callable[
            [AgentPlan, tuple[SubtaskEvaluation, ...], tuple[SubtaskEvaluation, ...]],
            Iterable[SubtaskSpec],
        ],
        max_replans: int = 3,
        max_followup_subtasks: int = 10,
    ) -> None:
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not isinstance(evaluator, AgentPlanEvaluator) or evaluator.coordinator is not coordinator:
            raise TypeError("evaluator must use the same coordinator")
        if not isinstance(evidence_store, AgentEvaluationEvidenceStore):
            raise TypeError("a durable AgentEvaluationEvidenceStore is required")
        if evaluator.evidence_store is not evidence_store:
            raise ValueError("evaluator must persist to the supplied evidence store")
        if not callable(build_followup):
            raise TypeError("build_followup must be callable")
        if type(max_replans) is not int or not 1 <= max_replans <= 20:
            raise ValueError("max_replans must be between 1 and 20")
        if type(max_followup_subtasks) is not int or not 1 <= max_followup_subtasks <= 20:
            raise ValueError("max_followup_subtasks must be between 1 and 20")
        self.coordinator = coordinator
        self.evaluator = evaluator
        self.evidence_store = evidence_store
        self.build_followup = build_followup
        self.max_replans = max_replans
        self.max_followup_subtasks = max_followup_subtasks

    def replan(self, *, actor_id: str, plan_id: str, round_number: int) -> ReplanResult:
        if type(round_number) is not int or not 1 <= round_number <= self.max_replans:
            raise ValueError("replan round exceeds the configured limit")
        evaluation = self.evaluator.evaluate(actor_id=actor_id, plan_id=plan_id)
        plan = self.coordinator.get_plan(actor_id=actor_id, plan_id=plan_id)
        plan_by_id = {item.subtask_id: item for item in plan.subtasks}
        receipts = self.evidence_store.list_plan(owner_id=actor_id, plan_id=plan_id)
        receipt_by_subtask: dict[str, VerificationReceipt] = {}
        for receipt in receipts:
            current = receipt_by_subtask.get(receipt.subtask_id)
            if current is None or (receipt.task_version, receipt.created_at) > (current.task_version, current.created_at):
                receipt_by_subtask[receipt.subtask_id] = receipt

        verified: list[SubtaskEvaluation] = []
        rejected: list[SubtaskEvaluation] = []
        pending: list[str] = []
        for item in evaluation.evaluations:
            subtask = plan_by_id.get(item.subtask_id)
            receipt = receipt_by_subtask.get(item.subtask_id)
            if subtask is None or subtask.task_id != item.task_id or receipt is None:
                pending.append(item.subtask_id)
                continue
            # The durable receipt must describe this exact task version and
            # verifier decision. Stale receipts cannot authorize a replan.
            if (receipt.task_id != item.task_id or receipt.task_version != item.task_version
                    or receipt.outcome != item.outcome or receipt.verifier_id != item.verifier_id
                    or receipt.result_digest != item.result_digest):
                pending.append(item.subtask_id)
                continue
            current_task = self.coordinator.runtime.get(actor_id=actor_id, task_id=item.task_id)
            if current_task.version != receipt.task_version:
                pending.append(item.subtask_id)
                continue
            if item.outcome == "verified":
                if not item.result_digest or self.evaluator._result_digest(current_task.result) != item.result_digest:
                    pending.append(item.subtask_id)
                    continue
                verified.append(item)
            elif item.outcome == "rejected":
                rejected.append(item)
            else:
                pending.append(item.subtask_id)

        if not rejected:
            return ReplanResult(
                plan_id, round_number,
                tuple(sorted(x.subtask_id for x in verified)),
                (), tuple(sorted(set(pending))), None,
            )

        proposed = self.build_followup(plan, tuple(verified), tuple(rejected))
        if isinstance(proposed, (str, bytes)):
            raise ValueError("follow-up builder must return SubtaskSpec values")
        try:
            items = tuple(proposed)
        except TypeError as exc:
            raise ValueError("follow-up builder output must be iterable") from exc
        if not 1 <= len(items) <= self.max_followup_subtasks:
            raise ValueError("follow-up plan exceeds the configured subtask limit")
        constrained = []
        for item in items:
            if not isinstance(item, SubtaskSpec):
                raise ValueError("follow-up builder returned a non-SubtaskSpec value")
            # A model or builder cannot lower approval or inject permission claims.
            constrained.append(replace(item, required_permissions=(), requires_approval=True))

        receipt_fingerprint = [
            [item.subtask_id, receipt_by_subtask[item.subtask_id].receipt_digest]
            for item in sorted(rejected, key=lambda value: value.subtask_id)
        ]
        request_digest = hashlib.sha256(json.dumps(
            {"source_plan": plan_id, "round": round_number, "rejected": receipt_fingerprint},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")).hexdigest()
        self.evidence_store.reserve_replan_round(
            owner_id=actor_id, plan_id=plan_id, round_number=round_number,
            request_digest=request_digest, max_rounds=self.max_replans,
        )
        idempotency_key = f"replan:{plan_id}:{round_number}:{request_digest}"
        followup = self.coordinator.submit(
            actor_id=actor_id, idempotency_key=idempotency_key, subtasks=tuple(constrained),
        )
        # Deliberately do not call advance(): follow-up tasks remain pending
        # until an authorized approver approves them through TaskRuntime.
        return ReplanResult(
            plan_id, round_number,
            tuple(sorted(x.subtask_id for x in verified)),
            tuple(sorted(x.subtask_id for x in rejected)),
            tuple(sorted(set(pending))), followup,
        )
