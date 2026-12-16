import tempfile
import unittest
from pathlib import Path

from learning.service import OwnerLearningService


class StrategyAdvisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = OwnerLearningService(Path(self.temp.name) / "learning")
        self.service.set_consent(
            "owner-a", local_learning=True, model_training=False, confirm=True,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_recommends_only_after_minimum_evidence_and_never_auto_applies(self):
        self.assertIsNone(self.service.strategy_recommendation(
            "owner-a", task_type="coding", min_samples=3,
        ))
        for outcome in ("success", "success", "partial"):
            self.service.record_strategy_outcome(
                "owner-a", task_type="coding", strategy_id="plan_first", outcome=outcome,
            )
        for outcome in ("failure", "failure", "partial"):
            self.service.record_strategy_outcome(
                "owner-a", task_type="coding", strategy_id="direct_edit", outcome=outcome,
            )
        result = self.service.strategy_recommendation(
            "owner-a", task_type="coding", min_samples=3,
        )
        self.assertEqual(result["strategy_id"], "plan_first")
        self.assertIn("conservative_score", result)
        self.assertLessEqual(result["conservative_score"], result["score"])
        self.assertTrue(result["recommendation_only"])
        self.assertFalse(result["auto_applied"])
        self.assertFalse(result["model_weights_changed"])

    def test_replaying_same_durable_event_is_idempotent(self):
        for _ in range(3):
            self.service.record_strategy_outcome(
                "owner-a", task_type="coding", strategy_id="plan_first",
                outcome="success", source_event_id="task-123:completed:4",
            )
        self.assertEqual(self.service.summary("owner-a")["total"], 1)

    def test_replaying_same_durable_event_is_idempotent(self):
        for _ in range(3):
            self.service.record_strategy_outcome(
                "owner-a", task_type="coding", strategy_id="plan_first",
                outcome="success", source_event_id="task-123:completed:4",
            )
        self.assertEqual(self.service.summary("owner-a")["total"], 1)
        with self.assertRaises(Exception):
            self.service.record_strategy_outcome(
                "owner-a", task_type="coding", strategy_id="plan_first",
                outcome="failure", source_event_id="task-123:completed:4",
            )

    def test_consent_off_returns_no_recommendation(self):
        self.service.set_consent(
            "owner-a", local_learning=False, model_training=False, confirm=True,
        )
        self.assertIsNone(self.service.strategy_recommendation(
            "owner-a", task_type="coding", min_samples=2,
        ))

    def test_owner_data_isolation(self):
        self.service.set_consent(
            "owner-b", local_learning=True, model_training=False, confirm=True,
        )
        for _ in range(3):
            self.service.record_strategy_outcome(
                "owner-a", task_type="research", strategy_id="cite_sources", outcome="success",
            )
        self.assertIsNone(self.service.strategy_recommendation(
            "owner-b", task_type="research", min_samples=2,
        ))

    def test_ratings_are_not_misclassified_as_strategy_execution(self):
        for rating in (5, 5, 5):
            self.service.record_user_feedback(
                "owner-a", task_type="coding", outcome="success", rating=rating,
            )
        self.assertIsNone(self.service.strategy_recommendation(
            "owner-a", task_type="coding", min_samples=2,
        ))

    def test_invalid_minimum_evidence_is_rejected(self):
        with self.assertRaises(ValueError):
            self.service.strategy_recommendation(
                "owner-a", task_type="coding", min_samples=1,
            )


if __name__ == "__main__":
    unittest.main()
