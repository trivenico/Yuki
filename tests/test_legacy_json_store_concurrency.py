import concurrent.futures
import multiprocessing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yuki_learning
import yuki_tasks
import yuki_security


def _record_learning_outcomes_in_process(path, batch, count):
    yuki_learning.HISTORY_FILE = Path(path)
    for index in range(count):
        result = yuki_learning.record_outcome(
            f"process-task-{batch}-{index}", "completed",
        )
        if not result.startswith("Outcome recorded."):
            raise AssertionError(result)


def _record_audit_events_in_process(path, batch, count):
    yuki_security.AUDIT_FILE = Path(path)
    for index in range(count):
        if not yuki_security.write_audit_event(
            f"process-task:{batch}:{index}", "completed",
        ):
            raise AssertionError("audit event was not persisted")


class LegacyJsonStoreConcurrencyTests(unittest.TestCase):
    def test_stale_task_snapshot_cannot_overwrite_a_newer_update(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.json"
            with patch.object(yuki_tasks, "TASKS_FILE", path):
                first_snapshot = yuki_tasks.load_tasks()
                stale_snapshot = yuki_tasks.load_tasks()
                self.assertEqual(yuki_tasks.add_task(first_snapshot, "first"), "Task added.")
                result = yuki_tasks.add_task(stale_snapshot, "stale second")
                self.assertIn("changed", result.lower())
                self.assertEqual(
                    [item["description"] for item in yuki_tasks.load_tasks()],
                    ["first"],
                )

    def test_learning_outcomes_are_not_lost_between_concurrent_writers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "learning.json"
            with patch.object(yuki_learning, "HISTORY_FILE", path):
                def record(batch):
                    for index in range(10):
                        result = yuki_learning.record_outcome(
                            f"task-{batch}-{index}", "completed"
                        )
                        if result != "Outcome recorded. Lessons are stored locally; the AI model is not trained or modified.":
                            raise AssertionError(result)

                with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                    list(pool.map(record, range(5)))
                self.assertEqual(len(yuki_learning.load_history()), 50)

    def test_learning_outcomes_are_not_lost_between_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "learning.json"
            context = multiprocessing.get_context("spawn")
            workers, records_per_worker = 4, 8
            processes = [
                context.Process(
                    target=_record_learning_outcomes_in_process,
                    args=(str(path), worker, records_per_worker),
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
                        self.fail("learning writer process did not finish")
                    self.assertEqual(process.exitcode, 0)
            finally:
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                        process.join(timeout=5)
            with patch.object(yuki_learning, "HISTORY_FILE", path):
                records = yuki_learning.load_history() if path.exists() else []
            self.assertEqual(len(records), workers * records_per_worker)
            self.assertEqual(
                {item["task"] for item in records},
                {
                    f"process-task-{worker}-{index}"
                    for worker in range(workers)
                    for index in range(records_per_worker)
                },
            )

    def test_audit_events_are_not_lost_between_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audit.json"
            context = multiprocessing.get_context("spawn")
            workers, records_per_worker = 4, 8
            processes = [
                context.Process(
                    target=_record_audit_events_in_process,
                    args=(str(path), worker, records_per_worker),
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
                        self.fail("audit writer process did not finish")
                    self.assertEqual(process.exitcode, 0)
            finally:
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                        process.join(timeout=5)
            with patch.object(yuki_security, "AUDIT_FILE", path):
                events = yuki_security.load_audit_events() if path.exists() else []
            self.assertEqual(len(events), workers * records_per_worker)
            self.assertEqual(
                {item["action"] for item in events},
                {
                    f"process-task:{worker}:{index}"
                    for worker in range(workers)
                    for index in range(records_per_worker)
                },
            )

    def test_security_audit_events_are_not_lost_between_concurrent_writers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audit.json"
            with patch.object(yuki_security, "AUDIT_FILE", path):
                def record(batch):
                    for index in range(10):
                        if not yuki_security.write_audit_event(
                            f"task:{batch}:{index}", "completed"
                        ):
                            raise AssertionError("audit event was not persisted")

                with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                    list(pool.map(record, range(5)))
                events = yuki_security.load_audit_events()
                self.assertEqual(len(events), 50)


if __name__ == "__main__":
    unittest.main()
