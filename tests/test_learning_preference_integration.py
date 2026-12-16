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


if __name__ == "__main__":
    unittest.main()
