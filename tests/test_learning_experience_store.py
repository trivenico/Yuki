"""Tests for the opt-in experience ledger."""
import tempfile
import unittest
from pathlib import Path


def _record_experience_batch(path: str, worker: str, result_queue) -> None:
    """Write distinct consented signals from an independent process."""
    try:
        store = ExperienceStore(path)
        for index in range(8):
            store.record(
                task_type="coding", outcome="success", strategy_id="plan_then_test",
                allow_local_learning=True,
                source_event_id=f"{worker}:{index}",
            )
    except Exception as exc:
        result_queue.put((worker, "error", type(exc).__name__, str(exc)))
    else:
        result_queue.put((worker, "ok"))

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
        self.assertEqual(summary["human_feedback"]["rating_count"], 1)
        self.assertEqual(summary["human_feedback"]["average_rating"], 5.0)
        self.assertEqual(summary["human_feedback"]["rating_distribution"]["5"], 1)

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

    def test_delete_all_clears_records(self):
        self.store.record(
            task_type="writing", outcome="partial", strategy_id="draft_review",
            allow_local_learning=True,
        )
        self.store.delete_all()
        self.assertEqual(self.store.summary()["total"], 0)


    def test_source_event_id_makes_replay_idempotent(self):
        kwargs = dict(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
            allow_local_learning=True, allow_model_training=False,
            source_event_id="task-123:completed:2",
        )
        self.assertTrue(self.store.record(**kwargs))
        self.assertTrue(self.store.record(**kwargs))
        self.assertEqual(self.store.summary()["total"], 1)

    def test_source_event_id_rejects_conflicting_replay(self):
        base = dict(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
            allow_local_learning=True, allow_model_training=False,
            source_event_id="task-123:completed:2",
        )
        self.store.record(**base)
        changed = dict(base, outcome="failure")
        with self.assertRaisesRegex(ExperienceStoreError, "source_event_id_conflicts"):
            self.store.record(**changed)
        self.assertEqual(self.store.summary()["total"], 1)

    def test_legacy_schema_is_migrated_in_memory_for_summary_and_next_write(self):
        import json
        legacy = {
            "schema_version": 1,
            "records": [{
                "task_type": "coding", "outcome": "success",
                "strategy_id": "plan_then_test", "user_rating": None,
                "model_training_eligible": False,
                "created_at": "2026-12-19T00:00:00+00:00",
            }],
        }
        self.store.path.write_text(json.dumps(legacy), encoding="utf-8")
        self.assertEqual(self.store.summary()["total"], 1)
        self.store.record(
            task_type="coding", outcome="partial", strategy_id="plan_then_test",
            allow_local_learning=True,
        )
        saved = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["schema_version"], 2)
        self.assertIsNone(saved["records"][0]["source_event_id"])
        self.assertEqual(len(saved["records"]), 2)



    def test_concurrent_process_writes_preserve_every_distinct_signal(self):
        import multiprocessing

        context = multiprocessing.get_context("spawn")
        results = context.Queue()
        workers = [
            context.Process(
                target=_record_experience_batch,
                args=(str(self.store.path), name, results),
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
                    self.fail("experience writer process timed out")
                self.assertEqual(worker.exitcode, 0)
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=5)
            results.close()
            results.join_thread()

        self.assertCountEqual(outcomes, [("writer-one", "ok"), ("writer-two", "ok")])
        self.assertEqual(self.store.summary()["total"], 16)

    def test_strategy_performance_returns_only_aggregates_and_excludes_human_feedback(self):
        for outcome in ("success", "success", "partial", "failure"):
            self.store.record(
                task_type="coding", outcome=outcome, strategy_id="plan_then_test",
                allow_local_learning=True,
            )
        self.store.record(
            task_type="coding", outcome="failure", strategy_id="user_feedback_v1",
            allow_local_learning=True, user_rating=1,
        )
        result = self.store.strategy_performance("coding")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["strategy_id"], "plan_then_test")
        self.assertEqual(result[0]["sample_count"], 4)
        self.assertEqual(result[0]["outcomes"]["success"], 2)
        self.assertIn("conservative_score", result[0])
        self.assertNotIn("records", result)

    def test_strategy_performance_rejects_unknown_task_family(self):
        with self.assertRaisesRegex(ExperienceStoreError, "unsupported task type"):
            self.store.strategy_performance("unknown")


    def test_rejects_duplicate_json_keys_in_persisted_ledger(self):
        self.store.path.write_text(
            '{"schema_version":2,"records":[{"task_type":"coding",'
            '"task_type":"writing"}]}',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ExperienceStoreError, "invalid JSON"):
            self.store.summary()

    def test_rejects_non_finite_json_numbers_in_persisted_ledger(self):
        self.store.path.write_text(
            '{"schema_version":NaN,"records":[]}', encoding="utf-8",
        )
        with self.assertRaisesRegex(ExperienceStoreError, "invalid JSON"):
            self.store.summary()


if __name__ == "__main__":
    unittest.main()
