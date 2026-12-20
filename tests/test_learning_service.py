import tempfile
import unittest
from pathlib import Path

from learning.service import OwnerLearningService
from core.conversation_store import ConversationStore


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

    def test_delete_all_removes_owner_records_without_touching_other_owner(self):
        for owner in ("alice", "bob"):
            self.service.set_consent(
                owner, local_learning=True, model_training=False, confirm=True,
            )
            self.service.record_task_outcome(owner, "success")
        self.service.delete_all("alice")
        self.assertEqual(self.service.summary("alice")["total"], 0)
        self.assertEqual(self.service.summary("bob")["total"], 1)


    def test_task_outcome_source_event_id_is_idempotent_and_owner_scoped(self):
        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        self.service.set_consent(
            "bob", local_learning=True, model_training=False, confirm=True,
        )
        self.assertTrue(self.service.record_task_outcome(
            "alice", "success", source_event_id="task-a:completed:1",
        ))
        self.assertTrue(self.service.record_task_outcome(
            "alice", "success", source_event_id="task-a:completed:1",
        ))
        self.assertEqual(self.service.summary("alice")["total"], 1)
        self.assertEqual(self.service.summary("bob")["total"], 0)
        with self.assertRaisesRegex(ValueError, "source_event_id_conflicts"):
            self.service.record_task_outcome(
                "alice", "failure", source_event_id="task-a:completed:1",
            )

    def test_user_feedback_source_event_id_is_idempotent(self):
        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        for _ in range(2):
            self.assertTrue(self.service.record_user_feedback(
                "alice", task_type="coding", outcome="success", rating=5,
                source_event_id="task-a:feedback:3",
            ))
        self.assertEqual(self.service.summary("alice")["total"], 1)


    def test_strategy_outcome_requires_consent_and_recommendation_is_advisory(self):
        self.assertFalse(self.service.record_strategy_outcome(
            "alice", task_type="coding", strategy_id="plan_then_test",
            outcome="success", source_event_id="strategy-event:1",
        ))
        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        for index, outcome in enumerate(("success", "success", "partial", "failure", "success")):
            self.assertTrue(self.service.record_strategy_outcome(
                "alice", task_type="coding", strategy_id="plan_then_test",
                outcome=outcome, source_event_id=f"strategy-event:{index}",
            ))
        recommendation = self.service.strategy_recommendation(
            "alice", task_type="coding", min_samples=5,
        )
        self.assertEqual(recommendation["strategy_id"], "plan_then_test")
        self.assertTrue(recommendation["recommendation_only"])
        self.assertFalse(recommendation["auto_applied"])
        self.assertFalse(recommendation["model_weights_changed"])
        self.assertIsNone(self.service.strategy_recommendation(
            "bob", task_type="coding", min_samples=2,
        ))


class OwnerLearningWorkFenceTests(unittest.TestCase):
    def test_learning_reads_and_writes_are_blocked_after_owner_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fence = ConversationStore(root / "conversations.sqlite3")
            service = OwnerLearningService(
                root / "learning", work_fence_store=fence,
            )
            fence.fence_owner_work(owner_id="alice", request_id="erase-learning-1")

            for operation in (
                lambda: service.get_consent("alice"),
                lambda: service.set_consent(
                    "alice", local_learning=True, model_training=False, confirm=True,
                ),
                lambda: service.record_task_outcome("alice", "success"),
                lambda: service.summary("alice"),
                lambda: service.record_preference(
                    "alice", task_type="planning", preferred_strategy="a",
                    rejected_strategy="b",
                ),
            ):
                with self.assertRaises(PermissionError):
                    operation()

            # The same durable fence must not affect a different owner.
            service.set_consent(
                "bob", local_learning=True, model_training=False, confirm=True,
            )
            self.assertTrue(service.record_task_outcome("bob", "success"))
            self.assertEqual(service.summary("bob")["total"], 1)

    def test_learning_without_optional_fence_remains_compatible(self):
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerLearningService(Path(directory) / "learning")
            self.assertEqual(
                service.get_consent("alice"),
                {"local_learning": False, "model_training": False},
            )


if __name__ == "__main__":
    unittest.main()
