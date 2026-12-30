import json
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

    def test_shared_erasure_fence_blocks_learning_reads_and_writes_but_allows_cleanup(self):
        from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned
        fence = OwnerErasureFence(str(Path(self.temp.name) / "owner-erasure.sqlite3"))
        fenced = OwnerLearningService(Path(self.temp.name) / "fenced-learning", erasure_fence=fence)
        fenced.set_consent("alice", local_learning=True, model_training=False, confirm=True)
        self.assertTrue(fenced.record_task_outcome("alice", "success"))
        fence.create_tombstone(owner_id="alice", request_id="erase-learning-1")
        with self.assertRaises(OwnerErasureTombstoned):
            fenced.summary("alice")
        with self.assertRaises(OwnerErasureTombstoned):
            fenced.record_task_outcome("alice", "failure")
        fenced.delete_owner("alice")
        self.assertEqual(fenced.experience_store_for_owner("alice").summary()["total"], 0)

    def test_learning_fence_constructor_requires_full_guard_contract(self):
        class IncompleteFence:
            def owner_read_guard(self, **kwargs): pass
            def owner_write_guard(self, **kwargs): pass
        with self.assertRaisesRegex(ValueError, "erasure_fence_invalid"):
            OwnerLearningService(Path(self.temp.name) / "invalid-learning", erasure_fence=IncompleteFence())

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

    def test_owner_identifiers_are_canonicalized_before_storage_access(self):
        self.service.set_consent(
            " alice ", local_learning=True, model_training=False, confirm=True,
        )
        self.assertTrue(self.service.record_task_outcome("alice", "success"))
        self.assertEqual(self.service.summary(" alice ")["total"], 1)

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

    def test_experience_source_event_id_rejects_secret_bearing_identifiers(self):
        from learning.experience_store import ExperienceStore, ExperienceStoreError

        store = ExperienceStore(Path(self.temp.name) / "experience.json")
        with self.assertRaisesRegex(ExperienceStoreError, "source_event_id"):
            store.record(
                task_type="workflow", outcome="success", strategy_id="task_runtime_v1",
                allow_local_learning=True, source_event_id="event:ghp_abcdefghijklmnopqrstuvwxyz123456",
            )
        self.assertTrue(store.record(
            task_type="workflow", outcome="success", strategy_id="task_runtime_v1",
            allow_local_learning=True, source_event_id="task:12345:completed:v1",
        ))
        self.assertEqual(store.summary()["total"], 1)

        persisted = json.loads(store.path.read_text(encoding="utf-8"))
        persisted["records"][0]["source_event_id"] = (
            "event:ghp_abcdefghijklmnopqrstuvwxyz123456"
        )
        store.path.write_text(json.dumps(persisted), encoding="utf-8")
        with self.assertRaisesRegex(ExperienceStoreError, "source event ID"):
            store.summary()

    def test_owner_namespace_rejects_symlinked_intermediate_directory(self):
        import os
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks unavailable")
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        owners = self.service.root / "owners"
        try:
            owners.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory symlink creation unavailable")
        with self.assertRaisesRegex(RuntimeError, "learning_owner_namespace_unsafe"):
            self.service.record_task_outcome("alice", "success")
        self.assertEqual(list(outside.iterdir()), [])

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

    def test_learning_consent_store_rejects_hard_linked_path(self):
        import os
        from learning.consent import LearningConsentError, LearningConsentStore

        source = Path(self.temp.name) / "consent-source.json"
        target = Path(self.temp.name) / "consent-linked.json"
        source.write_text('{"schema_version":1,"owners":{}}', encoding="utf-8")
        try:
            os.link(source, target)
        except (OSError, NotImplementedError):
            self.skipTest("hard-link creation unavailable")
        with self.assertRaisesRegex(LearningConsentError, "path_unsafe"):
            LearningConsentStore(target).get("alice")

    def test_repeated_consent_revocation_retries_failed_signal_erasure(self):
        from unittest.mock import patch
        from learning.experience_store import ExperienceStore

        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        self.service.record_task_outcome("alice", "success")
        with patch.object(ExperienceStore, "delete_all", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.service.set_consent(
                    "alice", local_learning=False, model_training=False, confirm=True,
                )

        self.assertEqual(self.service.get_consent("alice"), {
            "local_learning": False, "model_training": False,
        })
        # The retry must still erase data even though consent is already off.
        self.service.set_consent(
            "alice", local_learning=False, model_training=False, confirm=True,
        )
        self.assertEqual(self.service.experience_store_for_owner("alice").summary()["total"], 0)

    def test_delete_owner_revokes_consent_before_ledger_erasure(self):
        from unittest.mock import patch
        from learning.experience_store import ExperienceStore

        self.service.set_consent(
            "alice", local_learning=True, model_training=True, confirm=True,
        )
        self.service.record_task_outcome("alice", "success")
        with patch.object(ExperienceStore, "delete_all", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.service.delete_owner("alice")
        self.assertEqual(self.service.get_consent("alice"), {
            "local_learning": False, "model_training": False,
        })

    def test_delete_all_removes_owner_records_without_touching_other_owner(self):
        for owner in ("alice", "bob"):
            self.service.set_consent(
                owner, local_learning=True, model_training=False, confirm=True,
            )
            self.service.record_task_outcome(owner, "success")
        self.service.delete_all("alice")
        self.assertEqual(self.service.summary("alice")["total"], 0)
        self.assertEqual(self.service.summary("bob")["total"], 1)



    def test_consent_epoch_prevents_replaying_events_from_prior_consent_period(self):
        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        first_epoch = self.service.consent_state_for_owner("alice")["consent_epoch"]
        self.assertTrue(self.service.record_task_outcome(
            "alice", "success", expected_consent_epoch=first_epoch,
        ))
        self.service.set_consent(
            "alice", local_learning=False, model_training=False, confirm=True,
        )
        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        current_epoch = self.service.consent_state_for_owner("alice")["consent_epoch"]
        self.assertGreater(current_epoch, first_epoch)
        self.assertFalse(self.service.record_task_outcome(
            "alice", "failure", source_event_id="old-task-event",
            expected_consent_epoch=first_epoch,
        ))
        self.assertTrue(self.service.record_task_outcome(
            "alice", "success", source_event_id="new-task-event",
            expected_consent_epoch=current_epoch,
        ))
        self.assertEqual(self.service.summary("alice")["total"], 1)

    def test_legacy_consent_file_migrates_with_initial_generation(self):
        from learning.consent import LearningConsentStore

        path = Path(self.temp.name) / "legacy-consent.json"
        import hashlib
        owner_key = hashlib.sha256(b"alice").hexdigest()
        path.write_text(json.dumps({
            "schema_version": 1,
            "owners": {
                owner_key: {"local_learning": True, "model_training": False},
            },
        }), encoding="utf-8")
        store = LearningConsentStore(path)
        self.assertEqual(store.get_state("alice"), (True, False, 0))
        store.set(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        persisted = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["schema_version"], 2)
        self.assertEqual(persisted["owners"][owner_key]["consent_epoch"], 1)

    def test_user_feedback_replay_is_idempotent_and_conflicting_replay_is_rejected(self):
        from learning.experience_store import ExperienceStoreError

        self.service.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        kwargs = {
            "task_type": "coding",
            "outcome": "success",
            "rating": 5,
            "source_event_id": "feedback:task-42:rating:v1",
            "expected_consent_epoch": self.service.consent_state_for_owner("alice")["consent_epoch"],
        }
        self.assertTrue(self.service.record_user_feedback("alice", **kwargs))
        self.assertTrue(self.service.record_user_feedback("alice", **kwargs))
        self.assertEqual(self.service.summary("alice")["total"], 1)
        with self.assertRaisesRegex(ExperienceStoreError, "conflicts"):
            self.service.record_user_feedback(
                "alice", **{**kwargs, "rating": 2},
            )
        self.assertEqual(self.service.summary("alice")["total"], 1)


if __name__ == "__main__":
    unittest.main()
