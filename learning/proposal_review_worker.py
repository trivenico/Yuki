"""Execute approved proposal-review tasks through Yuki specialist workers.

Only exact workflow names belonging to one review plan are claimable. Worker
outputs are untrusted text and must pass a strict JSON schema before recording.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Callable, Mapping

from automation.agent_coordinator import AgentPlan, SpecialistAgentCoordinator
from automation.specialist_worker import (
    SpecialistTaskWorker, build_handlers_from_provider_manager,
)
from automation.task_runtime import TaskRecord, TaskRuntime
from learning.proposal_review import ProposalReviewEngine, ReviewPacket
from learning.control_plane import LearningControlPlane

_ROLE_BY_SUBTASK = {
    "review_security": "security",
    "review_architecture": "architecture",
    "review_testing": "testing",
    "review_evaluation": "evaluation",
}
_ALLOWED_FINDINGS = frozenset({
    "none", "missing_evidence", "scope_too_broad", "privacy_risk",
    "permission_risk", "compatibility_risk", "insufficient_tests",
    "weak_evaluation", "rollback_gap", "operational_risk",
})
_ALLOWED_VERDICTS = frozenset({"pass", "concerns", "block"})


class ProposalReviewExecutionError(ValueError):
    """A specialist result cannot be safely accepted as a review opinion."""


@dataclass(frozen=True, slots=True)
class ProposalReviewExecution:
    plan: AgentPlan
    task_results: tuple[TaskRecord, ...]
    packet: ReviewPacket


def parse_review_output(output: str) -> tuple[str, tuple[str, ...]]:
    """Parse strict JSON; reject prose, duplicate keys, extra fields and invalid codes."""
    if not isinstance(output, str) or not output.strip() or len(output) > 4_000 or "\x00" in output:
        raise ProposalReviewExecutionError("specialist review output is empty or outside bounds")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ProposalReviewExecutionError("specialist review output contains duplicate keys")
            result[key] = value
        return result

    try:
        data = json.loads(output, object_pairs_hook=unique_object)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ProposalReviewExecutionError("specialist review output must be one JSON object") from exc
    if not isinstance(data, dict) or set(data) != {"verdict", "findings"}:
        raise ProposalReviewExecutionError("specialist review output has an unexpected schema")
    verdict = data["verdict"]
    findings = data["findings"]
    if not isinstance(verdict, str) or verdict not in _ALLOWED_VERDICTS:
        raise ProposalReviewExecutionError("specialist verdict is not allow-listed")
    if (not isinstance(findings, list) or not 1 <= len(findings) <= 8
            or any(not isinstance(item, str) or item not in _ALLOWED_FINDINGS for item in findings)
            or len(set(findings)) != len(findings)):
        raise ProposalReviewExecutionError("specialist findings are not allow-listed")
    if (verdict == "pass" and findings != ["none"]) or (verdict != "pass" and "none" in findings):
        raise ProposalReviewExecutionError("specialist verdict and findings are inconsistent")
    return verdict, tuple(findings)


def build_proposal_review_handlers(provider_manager, *, provider_preferences=None,
                                   allow_cloud: bool = False) -> dict[str, Callable[[str], str]]:
    """Build strict JSON-only review handlers using Yuki's provider privacy routing.

    Cloud providers remain disabled unless the host explicitly opts in. Provider
    routing never falls back beyond the configured selection/preferences.
    """
    role_map = {
        "agent_security": "proposal_security",
        "agent_architecture": "proposal_architecture",
        "agent_testing": "proposal_testing",
        "agent_evaluation": "proposal_evaluation",
    }
    return build_handlers_from_provider_manager(
        provider_manager, role_map,
        provider_preferences=provider_preferences, allow_cloud=allow_cloud,
    )


class ProposalReviewWorker:
    """Run only the approved tasks belonging to one proposal review plan."""

    def __init__(self, runtime: TaskRuntime, coordinator: SpecialistAgentCoordinator,
                 reviews: ProposalReviewEngine, *, worker_id: str, service_actor_id: str,
                 handlers: Mapping[str, Callable[[str], str]],
                 reviewer_identity: Callable[[str, str, str], str],
                 learning_control: LearningControlPlane):
        if not isinstance(runtime, TaskRuntime) or not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("runtime and coordinator are required")
        if not isinstance(reviews, ProposalReviewEngine):
            raise TypeError("reviews must be a ProposalReviewEngine")
        if not callable(reviewer_identity):
            raise TypeError("trusted reviewer_identity callback is required")
        if not isinstance(learning_control, LearningControlPlane):
            raise TypeError("a durable LearningControlPlane is required")
        self.runtime = runtime
        self.coordinator = coordinator
        self.reviews = reviews
        self.worker_id = worker_id
        self.service_actor_id = service_actor_id
        self.handlers = dict(handlers)
        self.reviewer_identity = reviewer_identity
        self.learning_control = learning_control

    def execute_approved(self, *, actor_id: str, plan_id: str, packet_id: str) -> ProposalReviewExecution:
        """Advance the plan, execute only its approved tasks, and validate completed outputs."""
        if not isinstance(packet_id, str) or len(packet_id) != 27 or not packet_id.startswith("review-"):
            raise ProposalReviewExecutionError("review packet ID is invalid")
        self._packet(packet_id)
        if self.learning_control.is_paused():
            raise ProposalReviewExecutionError("learning execution is paused or its control state is unavailable")
        plan = self.coordinator.advance(actor_id=actor_id, plan_id=plan_id)
        if plan.idempotency_key != "proposal-review:" + packet_id:
            raise ProposalReviewExecutionError("agent plan is not bound to this review packet")
        subtask_roles = {item.subtask_id: _ROLE_BY_SUBTASK.get(item.subtask_id) for item in plan.subtasks}
        if len(plan.subtasks) != 4 or set(subtask_roles) != set(_ROLE_BY_SUBTASK) or any(
            role is None for role in subtask_roles.values()
        ):
            raise ProposalReviewExecutionError("agent plan does not match the four-role review contract")
        by_agent = {}
        allowed_names = []
        task_to_role = {}
        for item in plan.subtasks:
            if not item.task_id:
                continue
            role = subtask_roles[item.subtask_id]
            if (item.required_capabilities != ("proposal_review_" + role,)
                    or item.required_permissions or not item.requires_approval):
                raise ProposalReviewExecutionError("review task capability or approval contract changed")
            workflow_name = "agent-" + item.agent_id + "-" + item.subtask_id
            allowed_names.append(workflow_name)
            task_to_role[item.task_id] = (item.agent_id, role)
            by_agent[item.agent_id] = role
        if not allowed_names:
            return ProposalReviewExecution(plan, (), self._packet(packet_id))
        if any(agent_id not in self.handlers for agent_id in by_agent):
            raise ProposalReviewExecutionError("a required specialist handler is not configured")
        worker = SpecialistTaskWorker(
            self.runtime, worker_id=self.worker_id, service_actor_id=self.service_actor_id,
            handlers={agent_id: self.handlers[agent_id] for agent_id in by_agent},
            allowed_workflow_names=tuple(sorted(allowed_names)),
            claim_allowed=lambda: not self.learning_control.is_paused(),
        )
        worker.run_concurrently(max_workers=min(4, len(allowed_names)), max_tasks=len(allowed_names))
        # Re-read tasks so a crash after completion but before review persistence
        # can be recovered on the next invocation.
        task_records = {}
        for task_id in task_to_role:
            task_records[task_id] = self.runtime.get(actor_id=self.service_actor_id, task_id=task_id)
        packet = self._packet(packet_id)
        recorded_roles = {item.reviewer_role for item in packet.reviews}
        for task_id, task in task_records.items():
            if packet.status == "blocked":
                break
            route = task_to_role.get(task_id)
            if route is None or task.state != "succeeded" or not isinstance(task.result, dict):
                continue
            agent_id, role = route
            if role in recorded_roles:
                continue
            if task.result.get("specialist") != agent_id or task.result.get("execution") != "text-only":
                raise ProposalReviewExecutionError("worker result provenance does not match assigned specialist")
            verdict, findings = parse_review_output(task.result.get("output"))
            try:
                reviewer_id = self.reviewer_identity(agent_id, role, packet_id)
            except Exception as exc:
                raise ProposalReviewExecutionError("reviewer identity could not be established") from exc
            if not isinstance(reviewer_id, str) or not reviewer_id.strip() or len(reviewer_id) > 200:
                raise ProposalReviewExecutionError("trusted reviewer identity is invalid")
            packet = self.reviews.submit_review(
                packet_id, reviewer_role=role, reviewer_id=reviewer_id,
                verdict=verdict, findings=findings,
            )
            recorded_roles.add(role)
        return ProposalReviewExecution(plan, tuple(task_records.values()), packet)


    def _packet(self, packet_id: str) -> ReviewPacket:
        packet = next((item for item in self.reviews.list_packets(limit=500)
                       if item.packet_id == packet_id), None)
        if packet is None:
            raise ProposalReviewExecutionError("review packet was not found")
        return packet