import tempfile
import unittest
from pathlib import Path

from learning.service import OwnerLearningService


class OwnerLearningServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = OwnerLearningService(Path(self.temp.name) / "learning")

    def tearDown(self):
        self.temp.cleanup()

    def test_consent_defaults_off_and_training_requires_local_learning(self):
        self.assertEqual(
            self.service.get_consent("alice"),
            {"local_learning": False, "model_training": False},
        )
        with self.assertRaisesRegex(ValueError, "model_training_requires_local_learning"):
            self.service.set_consent(
                "alice", local_learning=False, model_training=True, confirm=True,
            )
        self.assertFalse(self.service.record_task_outcome("alice", "success"))

    def test_owner_isolation_and_explicit_dual_consent(self):
        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        self.assertTrue(self.service.record_task_outcome("alice", "success"))
        self.assertEqual(self.service.summary("alice")["total"], 1)
        self.assertEqual(self.service.summary("bob")["total"], 0)
        self.assertEqual(
            self.service.get_consent("bob"),
            {"local_learning": False, "model_training": False},
        )

    def test_model_training_eligibility_requires_both_consents(self):
        self.service.set_consent(
            "alice", local_learning=True, model_training=True, confirm=True,
        )
        self.service.record_task_outcome("alice", "failure")
        self.assertEqual(self.service.summary("alice")["training_eligible_signals"], 1)

    def test_disabled_consent_hides_any_existing_aggregate(self):
        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        self.service.record_task_outcome("alice", "success")
        self.service.set_consent(
            "alice", local_learning=False, model_training=False, confirm=True,
        )
        self.assertEqual(self.service.summary("alice")["total"], 0)
        self.assertEqual(self.service.preference_summary("alice")["total_comparisons"], 0)

    def test_learning_consent_rejects_boolean_schema_version(self):
        from learning.consent import LearningConsentError
        self.service.consent_store.path.write_text(
            '{"schema_version":true,"owners":{}}', encoding="utf-8",
        )
        with self.assertRaises(LearningConsentError):
            self.service.get_consent("alice")

    def test_learning_consent_store_rejects_symlink(self):
        from learning.consent import LearningConsentError, LearningConsentStore

        consent_path = Path(self.temp.name) / "separate-consent.json"
        outside = Path(self.temp.name) / "outside-consent.json"
        outside.write_text('{"schema_version":1,"owners":{}}', encoding="utf-8")
        store = LearningConsentStore(consent_path)
        try:
            consent_path.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(LearningConsentError):
            store.get("alice")

    def test_preference_signals_are_owner_scoped_and_consent_gated(self):
        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        self.assertTrue(self.service.record_preference(
            "alice", task_type="coding", preferred_strategy="plan_first",
            rejected_strategy="direct",
        ))
        self.assertEqual(self.service.preference_summary("alice")["total_comparisons"], 1)
        self.assertEqual(self.service.preference_summary("bob")["total_comparisons"], 0)

    def test_revoking_either_consent_scope_erases_owner_learning_data(self):
        self.service.set_consent(
            "alice", local_learning=True, model_training=True, confirm=True,
        )
        self.service.record_task_outcome("alice", "success")
        self.service.record_preference(
            "alice", task_type="research", preferred_strategy="verify",
            rejected_strategy="guess",
        )
        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        self.assertEqual(self.service.summary("alice")["total"], 0)
        self.assertEqual(self.service.preference_summary("alice")["total_comparisons"], 0)

    def test_delete_all_removes_owner_records_without_touching_other_owner(self):
        for owner in ("alice", "bob"):
            self.service.set_consent(
                owner, local_learning=True, model_training=False, confirm=True,
            )
            self.service.record_task_outcome(owner, "success")
        self.service.delete_all("alice")
        self.assertEqual(self.service.summary("alice")["total"], 0)
        self.assertEqual(self.service.summary("bob")["total"], 1)

    def test_delete_owner_erases_learning_data_and_consent_without_touching_others(self):
        for owner in ("alice", "bob"):
            self.service.set_consent(
                owner, local_learning=True, model_training=True, confirm=True,
            )
            self.service.record_task_outcome(owner, "success")
            self.service.record_preference(
                owner, task_type="coding", preferred_strategy="plan_first",
                rejected_strategy="direct",
            )
        self.service.delete_owner("alice")
        self.assertEqual(
            self.service.get_consent("alice"),
            {"local_learning": False, "model_training": False},
        )
        self.assertEqual(self.service.summary("alice")["total"], 0)
        self.assertEqual(self.service.preference_summary("alice")["total_comparisons"], 0)
        self.assertEqual(
            self.service.get_consent("bob"),
            {"local_learning": True, "model_training": True},
        )
        self.assertEqual(self.service.summary("bob")["total"], 1)
        self.assertEqual(self.service.preference_summary("bob")["total_comparisons"], 1)
        self.service.delete_owner("alice")


if __name__ == "__main__":
    unittest.main()
