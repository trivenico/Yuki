"""Tests for the opt-in experience ledger."""
import tempfile
import unittest
from pathlib import Path

from learning.experience_store import ExperienceStore, ExperienceStoreError


class ExperienceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = ExperienceStore(Path(self.temp.name) / "experiences.json")

    def tearDown(self):
        self.temp.cleanup()

    def test_default_no_consent_stores_nothing(self):
        self.assertFalse(self.store.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
            allow_local_learning=False,
        ))
        self.assertEqual(self.store.summary()["total"], 0)

    def test_local_learning_and_training_consent_are_separate(self):
        self.assertTrue(self.store.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
            allow_local_learning=True, allow_model_training=False, user_rating=5,
        ))
        summary = self.store.summary()
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["training_eligible_signals"], 0)
        self.assertEqual(summary["by_task_type"]["coding"]["success"], 1)

    def test_training_eligibility_requires_explicit_second_consent(self):
        self.store.record(
            task_type="research", outcome="user_corrected", strategy_id="verify_sources",
            allow_local_learning=True, allow_model_training=True,
        )
        summary = self.store.summary()
        self.assertEqual(summary["training_eligible_signals"], 1)
        self.assertFalse(summary["contains_conversation_content"])

    def test_invalid_fields_and_secrets_fail_closed(self):
        with self.assertRaises(ExperienceStoreError):
            self.store.record(
                task_type="coding", outcome="success", strategy_id="Bad ID",
                allow_local_learning=True,
            )
        with self.assertRaises(ExperienceStoreError):
            self.store.record(
                task_type="coding", outcome="success", strategy_id="safe",
                allow_local_learning=True, user_rating=6,
            )
        with self.assertRaises(ExperienceStoreError):
            self.store._validate_text("password=secret123", "lesson", 100)

    def test_consent_flags_require_real_booleans(self):
        with self.assertRaises(ExperienceStoreError):
            self.store.record(
                task_type="coding", outcome="success", strategy_id="safe",
                allow_local_learning=1,
            )

    def test_store_rejects_symlink_and_hardlink_paths(self):
        import os

        outside = Path(self.temp.name) / "outside.json"
        outside.write_text('{"private":"do not follow"}', encoding="utf-8")
        try:
            self.store.path.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ExperienceStoreError):
            self.store.summary()
        self.store.path.unlink()
        try:
            os.link(outside, self.store.path)
        except (OSError, NotImplementedError):
            self.skipTest("hard links unavailable")
        with self.assertRaises(ExperienceStoreError):
            self.store.summary()

    def test_rejects_boolean_schema_version(self):
        self.store.path.write_text(
            '{"schema_version":true,"records":[]}', encoding="utf-8",
        )
        with self.assertRaises(ExperienceStoreError):
            self.store.summary()

    def test_rejects_malformed_persisted_record_before_append(self):
        import json
        self.store.path.write_text(json.dumps({
            "schema_version": 1,
            "records": [{
                "task_type": [], "outcome": "success", "strategy_id": "safe",
                "user_rating": None, "model_training_eligible": False,
                "created_at": "2026-01-01T00:00:00+00:00",
            }],
        }), encoding="utf-8")
        with self.assertRaises(ExperienceStoreError):
            self.store.summary()
        with self.assertRaises(ExperienceStoreError):
            self.store.record(
                task_type="coding", outcome="success", strategy_id="safe",
                allow_local_learning=True,
            )

    def test_rejects_naive_persisted_timestamp(self):
        import json
        self.store.path.write_text(json.dumps({
            "schema_version": 1,
            "records": [{
                "task_type": "coding", "outcome": "success", "strategy_id": "safe",
                "user_rating": None, "model_training_eligible": False,
                "created_at": "2026-01-01T00:00:00",
            }],
        }), encoding="utf-8")
        with self.assertRaises(ExperienceStoreError):
            self.store.summary()

    def test_delete_all_clears_records(self):
        self.store.record(
            task_type="writing", outcome="partial", strategy_id="draft_review",
            allow_local_learning=True,
        )
        self.store.delete_all()
        self.assertEqual(self.store.summary()["total"], 0)


if __name__ == "__main__":
    unittest.main()
