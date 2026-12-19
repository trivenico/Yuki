"""Tests for Yuki's opt-in experience ledger."""
import os
import tempfile
import unittest
from pathlib import Path

from learning.experience_store import ExperienceStore, ExperienceStoreError


class ExperienceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = ExperienceStore(Path(self.temp.name) / "learning" / "experiences.json")

    def tearDown(self):
        self.temp.cleanup()

    def test_default_no_consent_stores_nothing(self):
        self.assertFalse(self.store.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
            allow_local_learning=False,
        ))
        self.assertEqual(self.store.summary()["total"], 0)

    def test_local_and_model_training_consents_are_independent(self):
        self.store.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
            allow_local_learning=True, allow_model_training=False, user_rating=5,
        )
        summary = self.store.summary()
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["training_eligible_signals"], 0)

    def test_training_eligibility_requires_both_consents(self):
        self.store.record(
            task_type="research", outcome="user_corrected", strategy_id="verify_sources",
            allow_local_learning=True, allow_model_training=True,
        )
        self.assertEqual(self.store.summary()["training_eligible_signals"], 1)

    def test_invalid_fields_and_non_boolean_consent_fail_closed(self):
        with self.assertRaises(ExperienceStoreError):
            self.store.record(
                task_type="coding", outcome="success", strategy_id="Bad ID",
                allow_local_learning=True,
            )
        with self.assertRaises(ExperienceStoreError):
            self.store.record(
                task_type="coding", outcome="success", strategy_id="safe",
                allow_local_learning=True, allow_model_training=1,
            )
        with self.assertRaises(ExperienceStoreError):
            self.store.record(
                task_type="coding", outcome="success", strategy_id="safe",
                allow_local_learning=True, user_rating=True,
            )

    def test_no_raw_text_or_secret_fields_are_accepted(self):
        with self.assertRaises(TypeError):
            self.store.record(
                task_type="coding", outcome="success", strategy_id="safe",
                allow_local_learning=True, prompt="private conversation",
            )

    def test_delete_all_clears_records(self):
        self.store.record(
            task_type="writing", outcome="partial", strategy_id="draft_review",
            allow_local_learning=True,
        )
        self.store.delete_all()
        self.assertEqual(self.store.summary()["total"], 0)

    def test_symlink_store_is_rejected(self):
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks unavailable")
        target = Path(self.temp.name) / "outside.json"
        target.write_text('{"schema_version":1,"records":[]}', encoding="utf-8")
        link = Path(self.temp.name) / "learning" / "linked.json"
        link.symlink_to(target)
        with self.assertRaises(ExperienceStoreError):
            ExperienceStore(link)

    def test_hardlinked_store_is_rejected(self):
        target = Path(self.temp.name) / "outside.json"
        target.write_text('{"schema_version":1,"records":[]}', encoding="utf-8")
        linked = Path(self.temp.name) / "learning" / "linked.json"
        try:
            os.link(target, linked)
        except (OSError, NotImplementedError):
            self.skipTest("hard links unavailable")
        with self.assertRaises(ExperienceStoreError):
            ExperienceStore(linked)


if __name__ == "__main__":
    unittest.main()
