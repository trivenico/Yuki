import json
import tempfile
import unittest
from pathlib import Path

from learning.service import OwnerLearningService
from learning.experience_store import ExperienceStore, ExperienceStoreError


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
        with self.assertRaises(ExperienceStoreError):
            self.service.record_strategy_outcome(
                "owner-a", task_type="coding", strategy_id="plan_first",
                outcome="failure", source_event_id="task-123:completed:4",
            )

    def test_pairwise_preference_event_replay_is_idempotent(self):
        kwargs = {
            "task_type": "coding",
            "preferred_strategy": "plan_first",
            "rejected_strategy": "direct_edit",
            "criterion": "accuracy",
            "source_event_id": "task:42:preference:v1",
        }
        self.assertTrue(self.service.record_preference("owner-a", **kwargs))
        self.assertTrue(self.service.record_preference("owner-a", **kwargs))
        self.assertEqual(self.service.preference_summary("owner-a")["total_comparisons"], 1)
        from learning.preference_store import PreferenceStoreError
        with self.assertRaisesRegex(PreferenceStoreError, "source_event_id_conflicts"):
            self.service.record_preference(
                "owner-a", **{**kwargs, "preferred_strategy": "direct_edit",
                              "rejected_strategy": "plan_first"}
            )
        self.assertEqual(self.service.preference_summary("owner-a")["total_comparisons"], 1)

    def test_schema_v1_migrates_on_next_write(self):
        path = Path(self.temp.name) / "legacy-experiences.json"
        legacy_record = {
            "task_type": "coding", "outcome": "success",
            "strategy_id": "plan_first", "user_rating": None,
            "model_training_eligible": False,
            "created_at": "2026-12-16T10:00:00+00:00",
        }
        path.write_text(json.dumps({
            "schema_version": 1, "records": [legacy_record],
        }), encoding="utf-8")
        store = ExperienceStore(path)
        self.assertEqual(store.summary()["total"], 1)
        store.record(
            task_type="coding", outcome="partial", strategy_id="plan_first",
            allow_local_learning=True, source_event_id="task-legacy:completed:7",
        )
        upgraded = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(upgraded["schema_version"], 2)
        self.assertIsNone(upgraded["records"][0]["source_event_id"])
        self.assertEqual(
            upgraded["records"][1]["source_event_id"], "task-legacy:completed:7",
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
        consent_epoch = self.service.consent_state_for_owner("owner-a")["consent_epoch"]
        for rating in (5, 5, 5):
            self.service.record_user_feedback(
                "owner-a", task_type="coding", outcome="success", rating=rating,
                expected_consent_epoch=consent_epoch,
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
