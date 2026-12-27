import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from learning.preference_store import PreferenceStore, PreferenceStoreError


def _record_preference_signals_in_process(path: str, worker: int, count: int) -> None:
    """Spawn-safe writer for cross-process preference-ledger contention."""
    store = PreferenceStore(Path(path))
    for index in range(count):
        store.record(
            task_type="coding",
            preferred_strategy="plan_then_test",
            rejected_strategy="direct_edit",
            allow_local_learning=True,
            criterion="accuracy",
            source_event_id=f"worker-{worker}-event-{index}",
        )


class PreferenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "preferences.json"
        self.store = PreferenceStore(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_records_minimal_pairwise_signal_only_with_consent(self):
        self.assertFalse(self.store.record(
            task_type="coding", preferred_strategy="plan_then_code",
            rejected_strategy="direct_code", allow_local_learning=False,
        ))
        self.assertEqual(self.store.summary()["total_comparisons"], 0)
        self.assertTrue(self.store.record(
            task_type="coding", preferred_strategy="plan_then_code",
            rejected_strategy="direct_code", allow_local_learning=True,
            allow_model_training=True, criterion="accuracy",
        ))
        summary = self.store.summary()
        self.assertEqual(summary["total_comparisons"], 1)
        self.assertEqual(summary["preferred_strategy_counts"], {"plan_then_code": 1})
        self.assertEqual(summary["training_eligible_comparisons"], 1)
        self.assertFalse(summary["trains_models"])
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn("prompt", raw["records"][0])
        self.assertNotIn("response", raw["records"][0])

    def test_model_training_consent_is_separate_and_defaults_off(self):
        self.store.record(
            task_type="writing", preferred_strategy="outline_first",
            rejected_strategy="freeform", allow_local_learning=True,
        )
        self.assertEqual(self.store.summary()["training_eligible_comparisons"], 0)

    def test_rejects_invalid_or_identical_strategy_ids(self):
        base = {
            "task_type": "coding", "preferred_strategy": "same",
            "rejected_strategy": "same", "allow_local_learning": True,
        }
        with self.assertRaises(PreferenceStoreError):
            self.store.record(**base)
        base["preferred_strategy"] = "../unsafe"
        with self.assertRaises(PreferenceStoreError):
            self.store.record(**base)

    def test_rejects_invalid_consent_and_categories(self):
        args = {
            "task_type": "coding", "preferred_strategy": "a",
            "rejected_strategy": "b", "allow_local_learning": 1,
        }
        with self.assertRaises(PreferenceStoreError):
            self.store.record(**args)
        args["allow_local_learning"] = True
        args["criterion"] = "arbitrary"
        with self.assertRaises(PreferenceStoreError):
            self.store.record(**args)
        args["criterion"] = []
        with self.assertRaises(PreferenceStoreError):
            self.store.record(**args)
        args["criterion"] = "other"
        args["task_type"] = []
        with self.assertRaises(PreferenceStoreError):
            self.store.record(**args)

    def test_source_event_replay_is_idempotent_and_conflicts_are_rejected(self):
        args = {
            "task_type": "coding",
            "preferred_strategy": "plan_then_code",
            "rejected_strategy": "direct_code",
            "allow_local_learning": True,
            "criterion": "accuracy",
            "source_event_id": "task:42:feedback:v1",
        }
        self.assertTrue(self.store.record(**args))
        self.assertTrue(self.store.record(**args))
        self.assertEqual(self.store.summary()["total_comparisons"], 1)
        with self.assertRaisesRegex(
            PreferenceStoreError, "source_event_id_conflicts"
        ):
            self.store.record(**{**args, "preferred_strategy": "direct_code",
                                 "rejected_strategy": "plan_then_code"})
        self.assertEqual(self.store.summary()["total_comparisons"], 1)

    def test_schema_v1_migrates_to_v2_on_next_write(self):
        self.path.write_text(json.dumps({
            "schema_version": 1,
            "records": [{
                "task_type": "coding", "preferred_strategy": "a",
                "rejected_strategy": "b", "criterion": "other",
                "model_training_eligible": False,
                "created_at": "2026-12-16T10:00:00+00:00",
            }],
        }), encoding="utf-8")
        self.assertEqual(self.store.summary()["total_comparisons"], 1)
        self.store.record(
            task_type="coding", preferred_strategy="c", rejected_strategy="d",
            allow_local_learning=True,
        )
        upgraded = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(upgraded["schema_version"], 2)
        self.assertIsNone(upgraded["records"][0]["source_event_id"])
        self.assertIsNone(upgraded["records"][1]["source_event_id"])

    def test_rejects_duplicate_persisted_source_event_ids(self):
        args = {
            "task_type": "coding", "preferred_strategy": "a",
            "rejected_strategy": "b", "allow_local_learning": True,
            "source_event_id": "task:42:feedback:v1",
        }
        self.store.record(**args)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["records"].append(dict(data["records"][0]))
        self.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(PreferenceStoreError, "duplicate source event IDs"):
            self.store.summary()

    def test_delete_all_erases_comparisons(self):
        self.store.record(
            task_type="research", preferred_strategy="cite_sources",
            rejected_strategy="uncited", allow_local_learning=True,
        )
        self.store.delete_all()
        self.assertEqual(self.store.summary()["total_comparisons"], 0)

    def test_rejects_malformed_persisted_records_without_type_errors(self):
        self.path.write_text(json.dumps({
            "schema_version": 1,
            "records": [{
                "task_type": [], "preferred_strategy": "a",
                "rejected_strategy": "b", "criterion": "other",
                "model_training_eligible": False,
                "created_at": "2026-01-01T00:00:00+00:00",
            }],
        }), encoding="utf-8")
        with self.assertRaises(PreferenceStoreError):
            self.store.summary()
        with self.assertRaises(PreferenceStoreError):
            self.store.record(
                task_type="coding", preferred_strategy="c",
                rejected_strategy="d", allow_local_learning=True,
            )

    def test_rejects_naive_persisted_timestamp(self):
        self.path.write_text(json.dumps({
            "schema_version": 1,
            "records": [{
                "task_type": "coding", "preferred_strategy": "a",
                "rejected_strategy": "b", "criterion": "other",
                "model_training_eligible": False,
                "created_at": "2026-01-01T00:00:00",
            }],
        }), encoding="utf-8")
        with self.assertRaises(PreferenceStoreError):
            self.store.summary()

    def test_rejects_boolean_schema_version(self):
        self.path.write_text(json.dumps({
            "schema_version": True, "records": [],
        }), encoding="utf-8")
        with self.assertRaises(PreferenceStoreError):
            self.store.summary()

    def test_rejects_symlink_store(self):
        target = Path(self.temp.name) / "target.json"
        target.write_text('{"schema_version":1,"records":[]}', encoding="utf-8")
        try:
            self.path.symlink_to(target)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        with self.assertRaises(PreferenceStoreError):
            self.store.summary()

    def test_rejects_hard_linked_store(self):
        target = Path(self.temp.name) / "target.json"
        target.write_text('{"schema_version":1,"records":[]}', encoding="utf-8")
        try:
            self.path.hardlink_to(target)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"hard-link creation unavailable: {exc}")
        with self.assertRaisesRegex(PreferenceStoreError, "single-link"):
            self.store.summary()

    @unittest.skipUnless(__import__("os").name == "posix", "POSIX permission semantics")
    def test_opened_store_descriptor_is_restricted_to_owner(self):
        self.path.write_text('{"schema_version":1,"records":[]}', encoding="utf-8")
        self.path.chmod(0o644)
        self.assertEqual(self.store.summary()["total_comparisons"], 0)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)


    def test_independent_processes_do_not_lose_preference_signals(self):
        import multiprocessing

        context = multiprocessing.get_context("spawn")
        workers, signals_per_worker = 4, 10
        processes = [
            context.Process(
                target=_record_preference_signals_in_process,
                args=(str(self.path), worker, signals_per_worker),
            )
            for worker in range(workers)
        ]
        try:
            for process in processes:
                process.start()
            for process in processes:
                process.join(timeout=45)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
                    self.fail("preference writer process did not finish")
                self.assertEqual(process.exitcode, 0)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)

        self.assertEqual(
            self.store.summary()["total_comparisons"],
            workers * signals_per_worker,
        )
        persisted = json.loads(self.path.read_text(encoding="utf-8"))["records"]
        self.assertEqual(len({item["source_event_id"] for item in persisted}),
                         workers * signals_per_worker)


    def test_failed_atomic_persist_preserves_previous_preference_signal(self):
        self.store.record(
            task_type="coding", preferred_strategy="plan_then_test",
            rejected_strategy="direct_edit", allow_local_learning=True,
            source_event_id="stable-preference-event",
        )
        with patch(
            "learning.preference_store.atomic_write_json",
            side_effect=OSError("simulated disk full"),
        ):
            with self.assertRaisesRegex(OSError, "simulated disk full"):
                self.store.record(
                    task_type="research", preferred_strategy="cite_sources",
                    rejected_strategy="guess", allow_local_learning=True,
                    source_event_id="uncommitted-preference-event",
                )
        self.assertEqual(self.store.summary()["total_comparisons"], 1)
        persisted = json.loads(self.path.read_text(encoding="utf-8"))["records"]
        self.assertEqual([item["source_event_id"] for item in persisted],
                         ["stable-preference-event"])



if __name__ == "__main__":
    unittest.main()
