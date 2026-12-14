"""Tests for independent, persistent owner learning permissions."""
import json
import tempfile
import unittest
from pathlib import Path

from learning.consent import LearningConsentError, LearningConsentStore, OwnerLearningService


class LearningConsentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = LearningConsentStore(self.root / "consent.json")

    def tearDown(self):
        self.temp.cleanup()

    def test_missing_state_defaults_to_both_permissions_disabled(self):
        self.assertEqual(
            self.store.status("owner-a"),
            {"local_learning": False, "model_training": False},
        )

    def test_permissions_are_independent_and_persisted(self):
        self.store.set_enabled("owner-a", "model_training", True)
        self.assertEqual(
            self.store.status("owner-a"),
            {"local_learning": False, "model_training": True},
        )
        reopened = LearningConsentStore(self.root / "consent.json")
        self.assertEqual(reopened.status("owner-a")["model_training"], True)
        self.assertEqual(reopened.status("owner-b")["model_training"], False)

    def test_invalid_scope_and_non_boolean_values_fail_closed(self):
        with self.assertRaises(LearningConsentError):
            self.store.set_enabled("owner-a", "memory", True)
        with self.assertRaises(LearningConsentError):
            self.store.set_enabled("owner-a", "local_learning", 1)

    def test_corrupt_and_duplicate_state_is_not_overwritten(self):
        path = self.root / "consent.json"
        path.write_text('{"bad":true}', encoding="utf-8")
        with self.assertRaises(LearningConsentError):
            self.store.status("owner-a")
        self.assertEqual(path.read_text(encoding="utf-8"), '{"bad":true}')
        path.write_text('{"x":"a","x":"b"}', encoding="utf-8")
        with self.assertRaises(LearningConsentError):
            self.store.status("owner-a")

    def test_revoke_all_disables_both_scopes(self):
        self.store.set_enabled("owner-a", "local_learning", True)
        self.store.set_enabled("owner-a", "model_training", True)
        self.assertEqual(
            self.store.revoke_all("owner-a"),
            {"local_learning": False, "model_training": False},
        )

    def test_owner_service_records_only_when_local_learning_is_enabled(self):
        service = OwnerLearningService(self.root / "owner-a", "owner-a")
        self.assertFalse(service.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
        ))
        service.set_consent("local_learning", True)
        self.assertTrue(service.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
        ))
        self.assertEqual(service.summary()["total"], 1)
        self.assertEqual(service.summary()["training_eligible_signals"], 0)

    def test_model_training_eligibility_requires_both_independent_permissions(self):
        service = OwnerLearningService(self.root / "owner-a", "owner-a")
        service.set_consent("model_training", True)
        self.assertFalse(service.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
        ))
        service.set_consent("local_learning", True)
        self.assertTrue(service.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
        ))
        self.assertEqual(service.summary()["training_eligible_signals"], 1)

    def test_owner_services_use_isolated_ledgers_under_shared_root(self):
        shared_root = self.root / "shared-learning"
        owner_a = OwnerLearningService(shared_root, "owner-a")
        owner_b = OwnerLearningService(shared_root, "owner-b")
        owner_a.set_consent("local_learning", True)
        owner_a.record(task_type="coding", outcome="success", strategy_id="plan_then_test")
        self.assertEqual(owner_a.summary()["total"], 1)
        self.assertEqual(owner_b.summary()["total"], 0)
        self.assertFalse(owner_b.status()["local_learning"])

    def test_record_if_enabled_holds_current_independent_permissions(self):
        calls = []
        self.assertFalse(self.store.record_if_enabled(
            "owner-a", lambda **permissions: calls.append(permissions) or True,
        ))
        self.assertEqual(calls, [])
        self.store.set_enabled("owner-a", "model_training", True)
        self.store.set_enabled("owner-a", "local_learning", True)
        self.assertTrue(self.store.record_if_enabled(
            "owner-a", lambda **permissions: calls.append(permissions) or True,
        ))
        self.assertEqual(calls, [{
            "allow_local_learning": True, "allow_model_training": True,
        }])
        self.store.revoke_all("owner-a")
        self.assertFalse(self.store.record_if_enabled(
            "owner-a", lambda **permissions: calls.append(permissions) or True,
        ))
        self.assertEqual(len(calls), 1)

    def test_revoke_local_learning_stops_future_recording(self):
        service = OwnerLearningService(self.root / "owner-a", "owner-a")
        service.set_consent("local_learning", True)
        service.record(task_type="writing", outcome="success", strategy_id="draft_review")
        service.set_consent("local_learning", False)
        self.assertFalse(service.record(
            task_type="writing", outcome="success", strategy_id="draft_review",
        ))
        self.assertEqual(service.summary()["total"], 1)


if __name__ == "__main__":
    unittest.main()
