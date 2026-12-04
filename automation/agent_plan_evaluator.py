"""Independent, fail-closed verification for completed delegated subtasks.

This layer never changes workflow state or treats a worker's self-reported
success as proof. A trusted verifier must inspect the task output and return an
explicit decision. The coordinator remains the authority for dispatch/state.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from typing import Callable, Mapping

from automation.agent_coordinator import AgentPlan, PlannedSubtask, SpecialistAgentCoordinator
from automation.task_runtime import TaskRecord
from automation.agent_evaluation_evidence import AgentEvaluationEvidenceStore


@dataclass(frozen=True)
class VerificationDecision:
    accepted: bool
    verifier_id: str
    reason: str
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class SubtaskEvaluation:
    subtask_id: str
    task_id: str
    task_version: int
    outcome: str
    verifier_id: str
    result_digest: str
    reason: str
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class PlanEvaluation:
    plan_id: str
    evaluations: tuple[SubtaskEvaluation, ...]

    @property
    def verified_subtasks(self) -> tuple[str, ...]:
        return tuple(item.subtask_id for item in self.evaluations if item.outcome == "verified")

    @property
    def rejected_subtasks(self) -> tuple[str, ...]:
        return tuple(item.subtask_id for item in self.evaluations if item.outcome == "rejected")

    @property
    def pending_subtasks(self) -> tuple[str, ...]:
        return tuple(item.subtask_id for item in self.evaluations if item.outcome == "pending")


class AgentPlanEvaluator:
    """Evaluate terminal task outputs using explicitly configured trusted verifiers."""

    def __init__(
        self,
        coordinator: SpecialistAgentCoordinator,
        *,
        verifier_by_capability: Mapping[str, tuple[str, Callable[[PlannedSubtask, TaskRecord], VerificationDecision]]],
        max_evidence_items: int = 16,
        evidence_store: AgentEvaluationEvidenceStore | None = None,
    ) -> None:
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not isinstance(verifier_by_capability, Mapping):
            raise TypeError("verifier_by_capability must be a mapping")
        if type(max_evidence_items) is not int or not 1 <= max_evidence_items <= 64:
            raise ValueError("max_evidence_items must be between 1 and 64")
        verified = {}
        for capability, entry in verifier_by_capability.items():
            if not isinstance(capability, str) or not capability or len(capability) > 80:
                raise ValueError("verifier capability must be bounded text")
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError("verifier entries must be (verifier_id, callable) tuples")
            verifier_id, callback = entry
            if not isinstance(verifier_id, str) or not verifier_id or len(verifier_id) > 80:
                raise ValueError("verifier_id must be bounded text")
            if not callable(callback):
                raise TypeError("verifier callback must be callable")
            verified[capability] = (verifier_id, callback)
        self.coordinator = coordinator
        self.verifier_by_capability = verified
        if evidence_store is not None and not isinstance(evidence_store, AgentEvaluationEvidenceStore):
            raise TypeError("evidence_store must be an AgentEvaluationEvidenceStore")
        self.max_evidence_items = max_evidence_items
        self.evidence_store = evidence_store

    @staticmethod
    def _result_digest(result: object) -> str:
        try:
            canonical = json.dumps(
                result, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("task result is not canonical JSON evidence") from exc
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def evaluate(self, *, actor_id: str, plan_id: str) -> PlanEvaluation:
        plan = self.coordinator.get_plan(actor_id=actor_id, plan_id=plan_id)
        results = []
        for subtask in plan.subtasks:
            if subtask.task_id is None:
                continue
            task = self.coordinator.runtime.get(actor_id=actor_id, task_id=subtask.task_id)
            if task.state not in {"succeeded", "failed", "cancelled", "interrupted"}:
                results.append(SubtaskEvaluation(
                    subtask_id=subtask.subtask_id, task_id=task.task_id,
                    task_version=task.version, outcome="pending",
                    verifier_id="runtime-state", result_digest="",
                    reason="Task has not reached a terminal state.",
                    evidence=(),
                ))
                continue
            if task.state != "succeeded":
                results.append(SubtaskEvaluation(
                    subtask_id=subtask.subtask_id, task_id=task.task_id,
                    task_version=task.version, outcome="rejected",
                    verifier_id="runtime-state", result_digest="",
                    reason=f"Task terminated with state {task.state}.",
                    evidence=(),
                ))
                continue

            capabilities = tuple(subtask.required_capabilities)
            selected = next(
                (self.verifier_by_capability[item] for item in capabilities
                 if item in self.verifier_by_capability),
                None,
            )
            if selected is None:
                results.append(SubtaskEvaluation(
                    subtask_id=subtask.subtask_id, task_id=task.task_id,
                    task_version=task.version, outcome="pending",
                    verifier_id="unconfigured", result_digest=self._result_digest(task.result),
                    reason="No trusted verifier is configured for this capability.",
                    evidence=(),
                ))
                continue

            verifier_id, callback = selected
            # A verifier receives a detached snapshot; it cannot mutate the
            # authoritative TaskRecord or the coordinator's in-memory plan.
            snapshot = deepcopy(task)
            decision = callback(subtask, snapshot)
            if not isinstance(decision, VerificationDecision):
                raise TypeError("trusted verifier must return VerificationDecision")
            if decision.verifier_id != verifier_id:
                raise ValueError("verifier returned an unexpected verifier identity")
            if type(decision.accepted) is not bool:
                raise ValueError("verifier accepted must be a boolean")
            if not isinstance(decision.reason, str) or not decision.reason.strip() or len(decision.reason) > 1000:
                raise ValueError("verifier reason must be non-empty bounded text")
            if not isinstance(decision.evidence, tuple) or len(decision.evidence) > self.max_evidence_items:
                raise ValueError("verifier evidence must be a bounded tuple")
            if any(not isinstance(item, str) or not item.strip() or len(item) > 500 for item in decision.evidence):
                raise ValueError("verifier evidence references must be bounded non-empty text")
            results.append(SubtaskEvaluation(
                subtask_id=subtask.subtask_id, task_id=task.task_id,
                task_version=task.version,
                outcome="verified" if decision.accepted else "rejected",
                verifier_id=verifier_id,
                result_digest=self._result_digest(task.result),
                reason=decision.reason.strip(),
                evidence=decision.evidence,
            ))
        if self.evidence_store is not None:
            # Persistence failures propagate: volatile results must never be
            # mistaken for durable evidence by a downstream replanner.
            for item in results:
                self.evidence_store.append(owner_id=actor_id, plan_id=plan.plan_id, evaluation=item)
        return PlanEvaluation(plan_id=plan.plan_id, evaluations=tuple(results))
