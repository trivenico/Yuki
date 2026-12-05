"""Tests for trusted independent-review worker context resolution."""
import hashlib
import json
import unittest
from types import SimpleNamespace

from automation.independent_review_context import (
    IndependentReviewContextDenied, IndependentReviewContextResolver,
)
from automation.review_evidence_store import ResolvedReviewEvidence, ReviewEvidence


class FakeEvidenceStore:
    def __init__(self):
        self.calls = []
        self.payload = b"approved evidence"

    def resolve_for_review(self, **kwargs):
        self.calls.append(kwargs)
        metadata = ReviewEvidence(
            kwargs["evidence_ref"], "source-task", "text/plain",
            len(self.payload), kwargs["expected_sha256"], "2026-12-05T00:00:00+00:00",
        )
        return ResolvedReviewEvidence(metadata, self.payload)


class FakeRuntime:
    def __init__(self, reviewer_task):
        self.reviewer_task = reviewer_task
        self.source_task = SimpleNamespace(state="succeeded")

    def get(self, *, actor_id, task_id):
        if task_id == "review-task":
            return self.reviewer_task
        if task_id == "source-task":
            return self.source_task
        raise KeyError(task_id)


class FakeCoordinator:
    def __init__(self, runtime):
        self.runtime = runtime

    def get_plan(self, *, actor_id, plan_id):
        criterion = SimpleNamespace(
            criterion_id="criterion-1", evidence_ref="evidence-ref",
            expected_sha256="a" * 64,
            acceptance_statement="The source must substantiate the stated claim." ,
        )
        subtask = SimpleNamespace(
            subtask_id="subtask-1", status="succeeded", task_id="source-task",
            agent_id="executor-1", acceptance_criteria=(criterion,),
        )
        return SimpleNamespace(subtasks=(subtask,))

    def list_agents(self, *, actor_id):
        return [{
            "agent_id": "reviewer-1", "enabled": True,
            "capabilities": ("review",), "action": "emit",
        }]


class FakeProposalStore:
    def __init__(self, proposal):
        self.proposal = proposal

    def get(self, *, owner_id, review_id):
        return self.proposal


class FakeReviewCoordinator:
    def __init__(self, coordinator, proposal):
        self.coordinator = coordinator
        self.store = FakeProposalStore(proposal)


class IndependentReviewContextResolverTests(unittest.TestCase):
    def setUp(self):
        evidence_manifest = (("criterion-1", "evidence-ref", "a" * 64, "The source must substantiate the stated claim."),)
        canonical = json.dumps({
            "plan_id": "plan-1", "subtask_id": "subtask-1",
            "executor_agent_id": "executor-1", "reviewer_agent_id": "reviewer-1",
            "evidence_refs": ("evidence-ref",), "evidence_manifest": evidence_manifest,
        }, sort_keys=True, separators=(",", ":"))
        self.manifest_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        self.proposal = SimpleNamespace(
            status="approved_pending_task", evidence_manifest_digest=self.manifest_digest,
            reviewer_agent_id="reviewer-1", review_id="review-1",
            plan_id="plan-1", subtask_id="subtask-1",
            executor_agent_id="executor-1", evidence_refs=("evidence-ref",),
            evidence_manifest=evidence_manifest,
        )
        step = {
            "name": "independent_review", "action": "emit",
            "argument": json.dumps({
                "kind": "independent_review", "review_id": "review-1",
                "plan_id": "plan-1", "subtask_id": "subtask-1",
                "source_task_id": "source-task",
                "executor_agent_id": "executor-1", "reviewer_agent_id": "reviewer-1",
                "manifest_digest": self.manifest_digest,
            }),
            "requires_approval": True,
        }
        self.runtime = FakeRuntime(SimpleNamespace(
            state="running", lease_owner="worker-1",
            lease_expires_at="2099-01-01T00:00:00+00:00", steps=[step],
        ))
        self.evidence = FakeEvidenceStore()
        self.audit_events = []
        coordinator = FakeCoordinator(self.runtime)
        self.resolver = IndependentReviewContextResolver(
            review_coordinator=FakeReviewCoordinator(coordinator, self.proposal),
            evidence_store=self.evidence,
            authorize=lambda actor, action, resource: (
                actor == "owner-1" and action in {"agent:review:execute", "agent:review:read"}
            ),
            task_binding=lambda actor, review, digest: "review-task",
            reviewer_for_worker=lambda actor, worker: "reviewer-1" if worker == "worker-1" else None,
            audit=self.audit_events.append,
        )

    def test_resolves_only_approved_manifest_for_assigned_running_reviewer(self):
        context = self.resolver.resolve(
            actor_id="owner-1", review_id="review-1",
            reviewer_task_id="review-task", expected_manifest_digest=self.manifest_digest,
        )
        self.assertEqual(context.reviewer_agent_id, "reviewer-1")
        self.assertEqual(context.total_evidence_bytes, len(self.evidence.payload))
        self.assertTrue(context.evidence_is_untrusted_data)
        self.assertEqual([item.criterion_id for item in context.criteria], ["criterion-1"])
        self.assertEqual(context.criteria[0].acceptance_statement, "The source must substantiate the stated claim.")
        self.assertEqual(len(self.evidence.calls), 1)

    def test_rejects_wrong_materialized_task_before_reading_evidence(self):
        self.resolver._task_binding = lambda actor, review, digest: "another-task"
        with self.assertRaises(IndependentReviewContextDenied):
            self.resolver.resolve(
                actor_id="owner-1", review_id="review-1",
                reviewer_task_id="review-task", expected_manifest_digest=self.manifest_digest,
            )
        self.assertEqual(self.evidence.calls, [])

    def test_rejects_wrong_worker_identity_before_reading_evidence(self):
        self.resolver._reviewer_for_worker = lambda actor, worker: "executor-1"
        with self.assertRaises(IndependentReviewContextDenied):
            self.resolver.resolve(
                actor_id="owner-1", review_id="review-1",
                reviewer_task_id="review-task", expected_manifest_digest=self.manifest_digest,
            )
        self.assertEqual(self.evidence.calls, [])

    def test_rejects_unleased_task_before_reading_evidence(self):
        self.runtime.reviewer_task.state = "queued"
        with self.assertRaises(IndependentReviewContextDenied):
            self.resolver.resolve(
                actor_id="owner-1", review_id="review-1",
                reviewer_task_id="review-task", expected_manifest_digest=self.manifest_digest,
            )
        self.assertEqual(self.evidence.calls, [])

    def test_rejects_expired_worker_lease_before_reading_evidence(self):
        self.runtime.reviewer_task.lease_expires_at = "2000-01-01T00:00:00+00:00"
        with self.assertRaises(IndependentReviewContextDenied):
            self.resolver.resolve(
                actor_id="owner-1", review_id="review-1",
                reviewer_task_id="review-task", expected_manifest_digest=self.manifest_digest,
            )
        self.assertEqual(self.evidence.calls, [])

    def test_rejects_task_argument_scope_tampering(self):
        self.runtime.reviewer_task.steps[0]["argument"] = json.dumps({"review_id": "other-review"})
        with self.assertRaises(IndependentReviewContextDenied):
            self.resolver.resolve(
                actor_id="owner-1", review_id="review-1",
                reviewer_task_id="review-task", expected_manifest_digest=self.manifest_digest,
            )
        self.assertEqual(self.evidence.calls, [])


if __name__ == "__main__":
    unittest.main()
