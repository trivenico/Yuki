import json
import tempfile
import unittest
from pathlib import Path

from learning.preference_store import PreferenceStore, PreferenceStoreError


def _record_preference_batch(path: str, worker: str, result_queue) -> None:
    """Write distinct consented comparisons from an independent process."""
    try:
        store = PreferenceStore(path)
        for index in range(8):
            store.record(
                task_type="coding", preferred_strategy="plan_then_code",
                rejected_strategy="direct_code", allow_local_learning=True,
                source_event_id=f"{worker}:{index}",
            )
    except Exception as exc:
        result_queue.put((worker, "error", type(exc).__name__, str(exc)))
    else:
        result_queue.put((worker, "ok"))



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


    def test_concurrent_process_writes_preserve_every_distinct_comparison(self):
        import multiprocessing

        context = multiprocessing.get_context("spawn")
        results = context.Queue()
        workers = [
            context.Process(
                target=_record_preference_batch,
                args=(str(self.path), name, results),
            )
            for name in ("writer-one", "writer-two")
        ]
        for worker in workers:
            worker.start()
        try:
            outcomes = [results.get(timeout=45) for _ in workers]
            for worker in workers:
                worker.join(timeout=45)
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=5)
                    self.fail("preference writer process timed out")
                self.assertEqual(worker.exitcode, 0)
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=5)
            results.close()
            results.join_thread()

        self.assertCountEqual(outcomes, [("writer-one", "ok"), ("writer-two", "ok")])
        self.assertEqual(self.store.summary()["total_comparisons"], 16)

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
        self.path.symlink_to(target)
        with self.assertRaises(PreferenceStoreError):
            self.store.summary()


    def test_rejects_duplicate_json_keys_in_persisted_ledger(self):
        self.path.write_text(
            '{"schema_version":2,"records":[{"task_type":"coding",'
            '"task_type":"writing"}]}',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(PreferenceStoreError, "invalid JSON"):
            self.store.summary()

    def test_rejects_non_finite_json_numbers_in_persisted_ledger(self):
        self.path.write_text(
            '{"schema_version":NaN,"records":[]}', encoding="utf-8",
        )
        with self.assertRaisesRegex(PreferenceStoreError, "invalid JSON"):
            self.store.summary()


if __name__ == "__main__":
    unittest.main()
