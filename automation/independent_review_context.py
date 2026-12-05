"""Build a bounded, trusted evidence context for an executing reviewer task.

Only this server-side adapter resolves approved evidence bytes. Worker/model output
cannot choose owner, task, reviewer, manifest, or evidence references.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Callable

from automation.review_evidence_store import (
    ResolvedReviewEvidence,
    ReviewEvidenceStore,
)

_MAX_CRITERIA = 20
_MAX_CONTEXT_BYTES = 8 * 1024 * 1024


class IndependentReviewContextDenied(PermissionError):
    """The executing task is not bound to this approved independent review."""


@dataclass(frozen=True, slots=True)
class ReviewCriterionEvidence:
    criterion_id: str
    acceptance_statement: str
    evidence: ResolvedReviewEvidence


@dataclass(frozen=True, slots=True)
class IndependentReviewContext:
    review_id: str
    plan_id: str
    subtask_id: str
    reviewer_task_id: str
    reviewer_agent_id: str
    executor_agent_id: str
    manifest_digest: str
    criteria: tuple[ReviewCriterionEvidence, ...]
    total_evidence_bytes: int
    evidence_is_untrusted_data: bool = True


class IndependentReviewContextResolver:
    """Resolve only the exact approved evidence for a currently leased reviewer.

    Trusted callbacks:
    - task_binding returns the materialized task ID for this owner/review/digest.
    - reviewer_for_worker maps the authenticated TaskRuntime lease owner to the
      registered specialist identity; it must not trust task arguments.
    - authorize enforces the dedicated review-execution capability.
    """

    def __init__(
        self,
        *,
        review_coordinator,
        evidence_store: ReviewEvidenceStore,
        authorize: Callable[[str, str, str], bool],
        task_binding: Callable[[str, str, str], str | None],
        reviewer_for_worker: Callable[[str, str], str | None],
        audit: Callable[[dict], None],
        max_context_bytes: int = _MAX_CONTEXT_BYTES,
    ) -> None:
        if not callable(authorize) or not callable(task_binding):
            raise TypeError("authorization and task-binding callbacks are required.")
        if not callable(reviewer_for_worker) or not callable(audit):
            raise TypeError("worker identity and audit callbacks are required.")
        if not callable(getattr(evidence_store, "resolve_for_review", None)):
            raise TypeError("evidence_store must provide resolve_for_review().")
        if type(max_context_bytes) is not int or not 1 <= max_context_bytes <= 16 * 1024 * 1024:
            raise ValueError("max_context_bytes must be between 1 byte and 16 MiB.")
        if not callable(getattr(getattr(review_coordinator, "store", None), "get", None)):
            raise TypeError("review_coordinator.store must provide get().")
        if not callable(getattr(getattr(review_coordinator, "coordinator", None), "get_plan", None)):
            raise TypeError("review_coordinator.coordinator must provide get_plan().")
        self.review_coordinator = review_coordinator
        self.coordinator = review_coordinator.coordinator
        self.runtime = self.coordinator.runtime
        self.evidence_store = evidence_store
        self._authorize = authorize
        self._task_binding = task_binding
        self._reviewer_for_worker = reviewer_for_worker
        self._audit = audit
        self.max_context_bytes = max_context_bytes

    def _audit_event(self, actor: str, review: str, task: str, outcome: str) -> None:
        try:
            self._audit({
                "actor_id": actor,
                "action": "independent_review.context",
                "resource": review,
                "task_id": task,
                "outcome": outcome,
            })
        except Exception as exc:
            raise IndependentReviewContextDenied("review context audit is unavailable; operation denied.") from exc

    def resolve(
        self, *, actor_id: str, review_id: str, reviewer_task_id: str,
        expected_manifest_digest: str,
    ) -> IndependentReviewContext:
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be bounded non-empty text.")
        actor = actor_id.strip()
        for value, name in ((review_id, "review_id"), (reviewer_task_id, "reviewer_task_id")):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or chr(0) in value:
                raise ValueError(f"{name} must be bounded non-empty text.")
        if not isinstance(expected_manifest_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_manifest_digest):
            raise ValueError("expected_manifest_digest must be a lowercase SHA-256 digest.")
        try:
            authorized = (
                self._authorize(actor, "agent:review:execute", review_id) is True
                and self._authorize(actor, "agent:review:read", review_id) is True
            )
        except Exception:
            authorized = False
        if not authorized:
            self._audit_event(actor, review_id, reviewer_task_id, "denied")
            raise IndependentReviewContextDenied("review execution is not authorized.")

        proposal = self.review_coordinator.store.get(owner_id=actor, review_id=review_id)
        if proposal.status != "approved_pending_task":
            self._audit_event(actor, review_id, reviewer_task_id, "not_approved")
            raise IndependentReviewContextDenied("review proposal is not approved.")
        canonical_proposal = json.dumps({
            "plan_id": proposal.plan_id,
            "subtask_id": proposal.subtask_id,
            "executor_agent_id": proposal.executor_agent_id,
            "reviewer_agent_id": proposal.reviewer_agent_id,
            "evidence_refs": proposal.evidence_refs,
            "evidence_manifest": proposal.evidence_manifest,
        }, sort_keys=True, separators=(",", ":"))
        observed_manifest_digest = hashlib.sha256(canonical_proposal.encode("utf-8")).hexdigest()
        if (
            proposal.evidence_manifest_digest != expected_manifest_digest
            or observed_manifest_digest != expected_manifest_digest
        ):
            self._audit_event(actor, review_id, reviewer_task_id, "manifest_mismatch")
            raise IndependentReviewContextDenied("approved review manifest digest changed.")

        try:
            bound_task_id = self._task_binding(actor, review_id, expected_manifest_digest)
        except Exception as exc:
            self._audit_event(actor, review_id, reviewer_task_id, "task_binding_unavailable")
            raise IndependentReviewContextDenied("review task binding is unavailable.") from exc
        if bound_task_id != reviewer_task_id:
            self._audit_event(actor, review_id, reviewer_task_id, "task_binding_mismatch")
            raise IndependentReviewContextDenied("task is not the materialized reviewer task.")

        try:
            task = self.runtime.get(actor_id=actor, task_id=reviewer_task_id)
        except Exception as exc:
            self._audit_event(actor, review_id, reviewer_task_id, "task_unavailable")
            raise IndependentReviewContextDenied("reviewer task is unavailable.") from exc
        if task.state != "running" or not isinstance(task.lease_owner, str) or not task.lease_owner:
            self._audit_event(actor, review_id, reviewer_task_id, "task_not_leased")
            raise IndependentReviewContextDenied("reviewer task must be actively leased by a worker.")
        try:
            lease_expiry = datetime.fromisoformat(task.lease_expires_at)
            if lease_expiry.tzinfo is None or lease_expiry <= datetime.now(timezone.utc):
                raise ValueError("worker lease is expired or timezone-naive")
        except (TypeError, ValueError):
            self._audit_event(actor, review_id, reviewer_task_id, "task_lease_expired")
            raise IndependentReviewContextDenied("reviewer task lease is expired or invalid.")

        try:
            worker_agent = self._reviewer_for_worker(actor, task.lease_owner)
        except Exception:
            worker_agent = None
        if worker_agent != proposal.reviewer_agent_id:
            self._audit_event(actor, review_id, reviewer_task_id, "worker_identity_mismatch")
            raise IndependentReviewContextDenied("active worker is not the assigned independent reviewer.")

        plan = self.coordinator.get_plan(actor_id=actor, plan_id=proposal.plan_id)
        subtask = next((item for item in plan.subtasks if item.subtask_id == proposal.subtask_id), None)
        if (
            subtask is None or subtask.status != "succeeded" or not subtask.task_id
            or subtask.agent_id != proposal.executor_agent_id
        ):
            self._audit_event(actor, review_id, reviewer_task_id, "source_task_changed")
            raise IndependentReviewContextDenied("source mission task is no longer eligible for review.")
        source_task = self.runtime.get(actor_id=actor, task_id=subtask.task_id)
        if source_task.state != "succeeded":
            self._audit_event(actor, review_id, reviewer_task_id, "source_task_not_succeeded")
            raise IndependentReviewContextDenied("source task is no longer succeeded.")

        manifest = tuple(sorted(
            (item.criterion_id, item.evidence_ref, item.expected_sha256, item.acceptance_statement)
            for item in subtask.acceptance_criteria
        ))
        if (
            manifest != proposal.evidence_manifest or not 1 <= len(manifest) <= _MAX_CRITERIA
            or any(not isinstance(item[3], str) or not item[3].strip() for item in manifest)
        ): 
            self._audit_event(actor, review_id, reviewer_task_id, "source_manifest_changed")
            raise IndependentReviewContextDenied("source criteria no longer match the approved manifest.")

        registry = {
            item["agent_id"]: item
            for item in self.coordinator.list_agents(actor_id=actor)
        }
        if not isinstance(task.steps, list) or len(task.steps) != 1 or not isinstance(task.steps[0], dict):
            raise IndependentReviewContextDenied("reviewer task definition is invalid.")
        step = task.steps[0]
        reviewer = registry.get(proposal.reviewer_agent_id)
        if (
            reviewer is None or reviewer.get("enabled") is not True
            or not ({"review", "verification"} & set(reviewer.get("capabilities", ())))
            or reviewer.get("action") != step.get("action")
        ):
            self._audit_event(actor, review_id, reviewer_task_id, "reviewer_unavailable")
            raise IndependentReviewContextDenied("assigned reviewer is no longer enabled or task action changed.")

        if (
            step.get("name") != "independent_review"
            or step.get("requires_approval") is not True
            or step.get("action") != reviewer.get("action")
        ):
            raise IndependentReviewContextDenied("reviewer task is not the approved, approval-gated action.")

        try:
            argument = json.loads(step.get("argument", ""))
        except (TypeError, json.JSONDecodeError) as exc:
            raise IndependentReviewContextDenied("reviewer task routing metadata is invalid.") from exc
        expected_routing = {
            "kind": "independent_review",
            "review_id": proposal.review_id,
            "plan_id": proposal.plan_id,
            "subtask_id": proposal.subtask_id,
            "source_task_id": subtask.task_id,
            "executor_agent_id": proposal.executor_agent_id,
            "reviewer_agent_id": proposal.reviewer_agent_id,
            "manifest_digest": proposal.evidence_manifest_digest,
        }
        if not isinstance(argument, dict) or any(argument.get(key) != value for key, value in expected_routing.items()):
            raise IndependentReviewContextDenied("reviewer task routing metadata does not match trusted scope.")

        self._audit_event(actor, review_id, reviewer_task_id, "resolution_started")
        resolved_by_ref: dict[tuple[str, str], ResolvedReviewEvidence] = {}
        criteria: list[ReviewCriterionEvidence] = []
        total = 0
        try:
            for criterion_id, evidence_ref, digest, acceptance_statement in manifest:
                key = (evidence_ref, digest)
                evidence = resolved_by_ref.get(key)
                if evidence is None:
                    remaining = self.max_context_bytes - total
                    evidence = self.evidence_store.resolve_for_review(
                        actor_id=actor, review_id=review_id,
                        evidence_ref=evidence_ref, expected_sha256=digest,
                        max_bytes=remaining,
                    )
                    total += len(evidence.content)
                    resolved_by_ref[key] = evidence
                criteria.append(ReviewCriterionEvidence(criterion_id, acceptance_statement, evidence))
        except Exception:
            self._audit_event(actor, review_id, reviewer_task_id, "evidence_resolution_failed")
            raise

        self._audit_event(actor, review_id, reviewer_task_id, "resolved")
        return IndependentReviewContext(
            review_id=proposal.review_id, plan_id=proposal.plan_id,
            subtask_id=proposal.subtask_id, reviewer_task_id=reviewer_task_id,
            reviewer_agent_id=proposal.reviewer_agent_id,
            executor_agent_id=proposal.executor_agent_id,
            manifest_digest=proposal.evidence_manifest_digest,
            criteria=tuple(criteria), total_evidence_bytes=total,
        )
