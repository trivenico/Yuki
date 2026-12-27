"""Tests for the opt-in experience ledger."""
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from learning.experience_store import ExperienceStore, ExperienceStoreError


def _record_experience_signals_in_process(path: str, worker: int, count: int) -> None:
    """Spawn-safe writer for cross-process experience-ledger contention."""
    store = ExperienceStore(Path(path))
    for index in range(count):
        store.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
            allow_local_learning=True,
            source_event_id=f"worker-{worker}-event-{index}",
        )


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

    @unittest.skipUnless(__import__("os").name == "posix", "POSIX permission semantics")
    def test_opened_store_descriptor_is_restricted_to_owner(self):
        self.store.path.write_text('{"schema_version":2,"records":[]}', encoding="utf-8")
        self.store.path.chmod(0o644)
        self.assertEqual(self.store.summary()["total"], 0)
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)

    def test_store_rejects_duplicate_persisted_source_event_ids(self):
        self.store.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
            allow_local_learning=True, source_event_id="task:42:outcome:v1",
        )
        data = json.loads(self.store.path.read_text(encoding="utf-8"))
        data["records"].append(dict(data["records"][0]))
        self.store.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(
            ExperienceStoreError, "duplicate source event IDs"
        ):
            self.store.summary()

    def test_delete_all_clears_records(self):
        self.store.record(
            task_type="writing", outcome="partial", strategy_id="draft_review",
            allow_local_learning=True,
        )
        self.store.delete_all()
        self.assertEqual(self.store.summary()["total"], 0)


    def test_independent_processes_do_not_lose_experience_signals(self):
        import multiprocessing

        context = multiprocessing.get_context("spawn")
        workers, signals_per_worker = 4, 10
        processes = [
            context.Process(
                target=_record_experience_signals_in_process,
                args=(str(self.store.path), worker, signals_per_worker),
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
                    self.fail("experience writer process did not finish")
                self.assertEqual(process.exitcode, 0)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)

        self.assertEqual(self.store.summary()["total"], workers * signals_per_worker)


    def test_failed_atomic_persist_preserves_previous_experience_signal(self):
        self.store.record(
            task_type="coding", outcome="success", strategy_id="plan_then_test",
            allow_local_learning=True, source_event_id="stable-experience-event",
        )
        with patch(
            "learning.experience_store.atomic_write_json",
            side_effect=OSError("simulated disk full"),
        ):
            with self.assertRaisesRegex(OSError, "simulated disk full"):
                self.store.record(
                    task_type="research", outcome="failure", strategy_id="cite_sources",
                    allow_local_learning=True, source_event_id="uncommitted-experience-event",
                )
        self.assertEqual(self.store.summary()["total"], 1)
        persisted = json.loads(self.store.path.read_text(encoding="utf-8"))["records"]
        self.assertEqual([item["source_event_id"] for item in persisted],
                         ["stable-experience-event"])



if __name__ == "__main__":
    unittest.main()
