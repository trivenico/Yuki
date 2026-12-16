"""Regression tests for owner-scoped learning and consent erasure."""
import tempfile
import unittest
from pathlib import Path

from learning.consent import LearningConsentStore
from learning.service import OwnerLearningService


class LearningErasureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "learning"
        self.service = OwnerLearningService(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def _enable(self, owner):
        self.service.set_consent(
            owner, local_learning=True, model_training=True, confirm=True,
        )
        self.assertTrue(self.service.record_task_outcome(owner, "success"))
        self.assertTrue(self.service.record_preference(
            owner, task_type="coding", preferred_strategy="plan_then_test",
            rejected_strategy="direct_code", criterion="accuracy",
        ))

    def test_delete_owner_erases_signals_and_consent(self):
        self._enable("owner-a")
        self.assertEqual(self.service.summary("owner-a")["total"], 1)
        self.assertEqual(
            self.service.preference_summary("owner-a")["total_comparisons"], 1,
        )

        self.service.delete_owner("owner-a")

        self.assertEqual(
            self.service.get_consent("owner-a"),
            {"local_learning": False, "model_training": False},
        )
        self.assertEqual(self.service.summary("owner-a")["total"], 0)
        self.assertEqual(
            self.service.preference_summary("owner-a")["total_comparisons"], 0,
        )
        self.assertEqual(self.service.insights("owner-a"), [])

    def test_delete_owner_preserves_other_owners(self):
        self._enable("owner-a")
        self._enable("owner-b")

        self.service.delete_owner("owner-a")

        self.assertEqual(self.service.summary("owner-a")["total"], 0)
        self.assertEqual(self.service.summary("owner-b")["total"], 1)
        self.assertEqual(
            self.service.preference_summary("owner-b")["total_comparisons"], 1,
        )
        self.assertEqual(
            self.service.get_consent("owner-b"),
            {"local_learning": True, "model_training": True},
        )

    def test_consent_delete_is_idempotent_and_owner_scoped(self):
        store = LearningConsentStore(self.root / "consent.json")
        store.set(
            "owner-a", local_learning=True, model_training=False, confirm=True,
        )
        store.set(
            "owner-b", local_learning=True, model_training=True, confirm=True,
        )

        self.assertTrue(store.delete("owner-a"))
        self.assertFalse(store.delete("owner-a"))
        self.assertEqual(store.get("owner-a"), (False, False))
        self.assertEqual(store.get("owner-b"), (True, True))


if __name__ == "__main__":
    unittest.main()
