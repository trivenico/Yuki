import tempfile
import unittest
from pathlib import Path

from learning.service import OwnerLearningService


class OwnerPreferenceFeedbackIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = OwnerLearningService(Path(self.temp.name) / "learning")

    def tearDown(self):
        self.temp.cleanup()

    def test_pairwise_feedback_requires_owner_local_learning_consent(self):
        self.assertFalse(self.service.record_preference(
            "owner-a", task_type="coding", preferred_strategy="plan_first",
            rejected_strategy="direct_edit", criterion="accuracy",
        ))
        self.assertEqual(self.service.preference_summary("owner-a")["total_comparisons"], 0)
        self.service.set_consent(
            "owner-a", local_learning=True, model_training=False, confirm=True,
        )
        self.assertTrue(self.service.record_preference(
            "owner-a", task_type="coding", preferred_strategy="plan_first",
            rejected_strategy="direct_edit", criterion="accuracy",
        ))
        summary = self.service.preference_summary("owner-a")
        self.assertEqual(summary["total_comparisons"], 1)
        self.assertFalse(summary["trains_models"])
        self.assertFalse(summary["contains_conversation_content"])

    def test_pairwise_preference_recommendation_requires_evidence_and_is_advisory(self):
        self.assertIsNone(self.service.preference_recommendation(
            "owner-a", task_type="coding", min_samples=2,
        ))
        self.service.set_consent(
            "owner-a", local_learning=True, model_training=False, confirm=True,
        )
        self.service.record_preference(
            "owner-a", task_type="coding", preferred_strategy="plan_first",
            rejected_strategy="direct_edit", criterion="accuracy",
        )
        self.service.record_preference(
            "owner-a", task_type="coding", preferred_strategy="plan_first",
            rejected_strategy="direct_edit", criterion="completeness",
        )
        self.assertIsNone(self.service.preference_recommendation(
            "owner-a", task_type="coding", min_samples=3,
        ))
        recommendation = self.service.preference_recommendation(
            "owner-a", task_type="coding", min_samples=2,
        )
        self.assertEqual(recommendation["strategy_id"], "plan_first")
        self.assertEqual(recommendation["wins"], 2)
        self.assertEqual(recommendation["losses"], 0)
        self.assertEqual(recommendation["score"], 1.0)
        self.assertTrue(recommendation["recommendation_only"])
        self.assertFalse(recommendation["auto_applied"])
        self.assertFalse(recommendation["model_weights_changed"])

    def test_pairwise_preference_recommendation_counts_rejections_as_losses(self):
        self.service.set_consent(
            "owner-a", local_learning=True, model_training=False, confirm=True,
        )
        self.service.record_preference(
            "owner-a", task_type="research", preferred_strategy="cite_sources",
            rejected_strategy="freeform", criterion="accuracy",
        )
        self.service.record_preference(
            "owner-a", task_type="research", preferred_strategy="freeform",
            rejected_strategy="cite_sources", criterion="speed",
        )
        recommendation = self.service.preference_recommendation(
            "owner-a", task_type="research", min_samples=2,
        )
        self.assertEqual(recommendation["strategy_id"], "cite_sources")
        self.assertEqual(recommendation["wins"], 1)
        self.assertEqual(recommendation["losses"], 1)
        self.assertEqual(recommendation["score"], 0.5)

    def test_owner_preferences_are_isolated(self):
        self.service.set_consent(
            "owner-a", local_learning=True, model_training=False, confirm=True,
        )
        self.service.set_consent(
            "owner-b", local_learning=True, model_training=False, confirm=True,
        )
        self.service.record_preference(
            "owner-a", task_type="research", preferred_strategy="cite_sources",
            rejected_strategy="freeform", criterion="accuracy",
        )
        self.assertEqual(self.service.preference_summary("owner-a")["total_comparisons"], 1)
        self.assertEqual(self.service.preference_summary("owner-b")["total_comparisons"], 0)

    def test_revoking_learning_consent_erases_both_signal_ledgers(self):
        self.service.set_consent(
            "owner-a", local_learning=True, model_training=True, confirm=True,
        )
        self.service.record_preference(
            "owner-a", task_type="writing", preferred_strategy="outline",
            rejected_strategy="draft_first", criterion="clarity",
        )
        self.service.record_task_outcome("owner-a", "success")
        self.assertEqual(self.service.preference_summary("owner-a")["total_comparisons"], 1)
        self.service.set_consent(
            "owner-a", local_learning=False, model_training=False, confirm=True,
        )
        self.assertEqual(self.service.preference_summary("owner-a")["total_comparisons"], 0)
        self.assertEqual(self.service.summary("owner-a")["total"], 0)
        self.assertEqual(self.service.get_consent("owner-a"), {
            "local_learning": False, "model_training": False,
        })

    def test_owner_learning_erasure_removes_signals_and_consent_only_for_owner(self):
        for owner in ("owner-a", "owner-b"):
            self.service.set_consent(
                owner, local_learning=True, model_training=False, confirm=True,
            )
            self.service.record_preference(
                owner, task_type="planning", preferred_strategy="decompose",
                rejected_strategy="single_pass", criterion="completeness",
            )
        self.service.delete_owner("owner-a")
        self.assertEqual(self.service.get_consent("owner-a"), {
            "local_learning": False, "model_training": False,
        })
        self.assertEqual(self.service.preference_summary("owner-a")["total_comparisons"], 0)
        self.assertEqual(self.service.get_consent("owner-b")["local_learning"], True)
        self.assertEqual(self.service.preference_summary("owner-b")["total_comparisons"], 1)


    def test_consent_revocation_serializes_with_inflight_preference_write(self):
        import threading
        from unittest.mock import patch
        from learning.preference_store import PreferenceStore

        self.service.set_consent(
            "owner-a", local_learning=True, model_training=False, confirm=True,
        )
        entered = threading.Event()
        release = threading.Event()
        revoke_started = threading.Event()
        revoked = threading.Event()
        original_record = PreferenceStore.record

        def blocked_record(store, **kwargs):
            entered.set()
            if not release.wait(timeout=5):
                raise RuntimeError("test_write_release_timeout")
            return original_record(store, **kwargs)

        def write():
            self.service.record_preference(
                "owner-a", task_type="coding", preferred_strategy="plan_first",
                rejected_strategy="direct_edit", criterion="accuracy",
            )

        def revoke():
            revoke_started.set()
            self.service.set_consent(
                "owner-a", local_learning=False, model_training=False, confirm=True,
            )
            revoked.set()

        with patch.object(PreferenceStore, "record", blocked_record):
            writer = threading.Thread(target=write)
            writer.start()
            self.assertTrue(entered.wait(timeout=2))
            revoker = threading.Thread(target=revoke)
            revoker.start()
            self.assertTrue(revoke_started.wait(timeout=2))
            self.assertFalse(revoked.is_set())
            release.set()
            writer.join(timeout=3)
            revoker.join(timeout=3)

        self.assertFalse(writer.is_alive())
        self.assertFalse(revoker.is_alive())
        self.assertTrue(revoked.is_set())
        self.assertEqual(self.service.preference_summary("owner-a")["total_comparisons"], 0)
        self.assertFalse(self.service.get_consent("owner-a")["local_learning"])


if __name__ == "__main__":
    unittest.main()
