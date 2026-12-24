import os
import threading
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
from pathlib import Path

from automation.agent_evaluation import (
    AgentEvaluationEngine,
    EvaluationConflict,
    EvaluationError,
)


class AgentEvaluationEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.allowed = True
        self.engine = AgentEvaluationEngine(
            Path(self.tmp.name) / "reviews.sqlite3",
            registered_reviewer_ids=("security", "qa", "architecture"),
            authorize=lambda actor, action, subject: self.allowed and actor in {
                "security", "qa", "architecture", "supervisor"
            } and action in {"agent:review:submit", "agent:review:read"},
            required_reviews=2,
        )

    def submit(self, reviewer, verdict="approve", scores=None, findings=(), key=None):
        return self.engine.submit_review(
            actor_id=reviewer, reviewer_id=reviewer, subject_id="a" * 64,
            verdict=verdict, scores=scores or {"correctness": 5, "security": 4},
            findings=findings, idempotency_key=key or f"{reviewer}-review",
        )

    def test_waits_for_independent_quorum(self):
        self.submit("security")
        result = self.engine.consensus(actor_id="supervisor", subject_id="a" * 64)
        self.assertEqual(result.status, "awaiting_reviews")
        self.assertEqual(result.review_count, 1)

    def test_two_approvals_with_passing_scores_reach_consensus(self):
        self.submit("security")
        self.submit("qa")
        result = self.engine.consensus(actor_id="supervisor", subject_id="a" * 64)
        self.assertEqual(result.status, "approved")
        self.assertEqual(result.verdict_counts["approve"], 2)
        self.assertEqual(result.average_scores["correctness"], 5.0)

    def test_reject_is_a_veto(self):
        self.submit("security", "reject", findings=("Critical injection issue",))
        self.submit("qa")
        result = self.engine.consensus(actor_id="supervisor", subject_id="a" * 64)
        self.assertEqual(result.status, "rejected")
        self.assertTrue(result.unresolved_findings)

    def test_revision_vote_prevents_approval(self):
        self.submit("security")
        self.submit("qa", "revise", findings=("Missing regression test",))
        result = self.engine.consensus(actor_id="supervisor", subject_id="a" * 64)
        self.assertEqual(result.status, "revision_required")

    def test_low_scores_prevent_approval(self):
        self.submit("security", scores={"correctness": 2})
        self.submit("qa", scores={"correctness": 5})
        result = self.engine.consensus(actor_id="supervisor", subject_id="a" * 64)
        self.assertEqual(result.status, "revision_required")

    def test_same_reviewer_cannot_supply_second_independent_vote(self):
        self.submit("security")
        with self.assertRaises(EvaluationConflict):
            self.submit("security", key="second-key")

    def test_idempotency_and_conflict_detection(self):
        first = self.submit("security")
        again = self.submit("security")
        self.assertEqual(first.review_id, again.review_id)
        with self.assertRaises(EvaluationConflict):
            self.submit("security", verdict="reject", key="security-review")

    def test_spoofing_and_acl_failure_are_rejected(self):
        with self.assertRaises(PermissionError):
            self.engine.submit_review(
                actor_id="qa", reviewer_id="security", subject_id="a" * 64,
                verdict="approve", scores={"quality": 4}, findings=(),
                idempotency_key="spoof",
            )
        self.allowed = False
        with self.assertRaises(PermissionError):
            self.engine.consensus(actor_id="supervisor", subject_id="a" * 64)

    def test_authorization_callback_exception_fails_closed(self):
        engine = AgentEvaluationEngine(
            Path(self.tmp.name) / "exception.sqlite3",
            registered_reviewer_ids=("security", "qa"),
            authorize=lambda *_: (_ for _ in ()).throw(RuntimeError("policy unavailable")),
        )
        with self.assertRaises(PermissionError):
            engine.submit_review(
                actor_id="security", reviewer_id="security", subject_id="a" * 64,
                verdict="approve", scores={"quality": 4}, findings=(),
                idempotency_key="acl-error",
            )

    def test_invalid_scores_and_verdicts_are_rejected(self):
        with self.assertRaises(EvaluationError):
            self.submit("security", scores={"quality": 6})
        with self.assertRaises(EvaluationError):
            self.submit("security", verdict="maybe")
        with self.assertRaises(EvaluationError):
            self.submit("security", verdict=[])

    def test_revoked_reviewer_no_longer_counts_toward_consensus(self):
        self.submit("security")
        self.submit("qa")
        restricted = AgentEvaluationEngine(
            Path(self.tmp.name) / "reviews.sqlite3",
            registered_reviewer_ids=("security", "architecture"),
            authorize=lambda *_: True,
            required_reviews=2,
        )
        result = restricted.consensus(actor_id="supervisor", subject_id="a" * 64)
        self.assertEqual(result.status, "awaiting_reviews")
        self.assertEqual(result.review_count, 1)

    def test_reviews_survive_reopening_database(self):
        self.submit("security")
        reopened = AgentEvaluationEngine(
            Path(self.tmp.name) / "reviews.sqlite3",
            registered_reviewer_ids=("security", "qa"),
            authorize=lambda *_: True,
            required_reviews=2,
        )
        self.assertEqual(
            reopened.consensus(actor_id="supervisor", subject_id="a" * 64).review_count,
            1,
        )

    @unittest.skipUnless(os.name == "posix", "POSIX file mode assertion")
    def test_database_is_created_with_private_permissions(self):
        mode = Path(self.engine.database_path).stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)



    def test_subject_must_be_an_immutable_sha256_digest(self):
        with self.assertRaises(EvaluationError):
            self.engine.submit_review(
                actor_id="security", reviewer_id="security", subject_id="mutable-branch",
                verdict="approve", scores={"quality": 4}, findings=(),
                idempotency_key="mutable-subject",
            )
        with self.assertRaises(EvaluationError):
            self.engine.consensus(actor_id="supervisor", subject_id="mutable-branch")

    def test_subject_review_count_is_bounded_across_reviewer_registry_changes(self):
        limited = AgentEvaluationEngine(
            Path(self.tmp.name) / "bounded.sqlite3",
            registered_reviewer_ids=("security", "qa", "architecture"),
            authorize=lambda *_: True,
            required_reviews=2,
            max_reviews_per_subject=2,
        )
        for reviewer in ("security", "qa"):
            limited.submit_review(
                actor_id=reviewer, reviewer_id=reviewer, subject_id="b" * 64,
                verdict="approve", scores={"quality": 4}, findings=(),
                idempotency_key=f"{reviewer}-bounded",
            )
        with self.assertRaises(EvaluationError):
            limited.submit_review(
                actor_id="architecture", reviewer_id="architecture",
                subject_id="b" * 64, verdict="approve",
                scores={"quality": 4}, findings=(),
                idempotency_key="architecture-bounded",
            )
        result = limited.consensus(actor_id="supervisor", subject_id="b" * 64)
        self.assertEqual(result.review_count, 2)


    def test_concurrent_submissions_cannot_exceed_subject_review_limit(self):
        limited = AgentEvaluationEngine(
            Path(self.tmp.name) / "concurrent-bounded.sqlite3",
            registered_reviewer_ids=("security", "qa", "architecture"),
            authorize=lambda *_: True,
            required_reviews=2,
            max_reviews_per_subject=2,
        )
        start = threading.Barrier(3)

        def submit(reviewer):
            start.wait(timeout=3)
            try:
                limited.submit_review(
                    actor_id=reviewer, reviewer_id=reviewer,
                    subject_id="c" * 64, verdict="approve",
                    scores={"quality": 4}, findings=(),
                    idempotency_key=f"{reviewer}-concurrent",
                )
                return "accepted"
            except EvaluationError:
                return "bounded"

        with ThreadPoolExecutor(max_workers=3) as pool:
            outcomes = list(pool.map(submit, ("security", "qa", "architecture")))

        self.assertEqual(outcomes.count("accepted"), 2)
        self.assertEqual(outcomes.count("bounded"), 1)
        consensus = limited.consensus(
            actor_id="supervisor", subject_id="c" * 64,
        )
        self.assertEqual(consensus.review_count, 2)

    def test_subject_review_limit_configuration_is_validated(self):
        for value in (0, 257, True, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                AgentEvaluationEngine(
                    Path(self.tmp.name) / f"bad-limit-{value}.sqlite3",
                    registered_reviewer_ids=("security", "qa"),
                    authorize=lambda *_: True,
                    max_reviews_per_subject=value,
                )

    def test_reviewer_configuration_rejects_string_iterable(self):
        with self.assertRaises(ValueError):
            AgentEvaluationEngine(
                Path(self.tmp.name) / "bad.sqlite3",
                registered_reviewer_ids="security",
                authorize=lambda *_: True,
            )


if __name__ == "__main__":
    unittest.main()
