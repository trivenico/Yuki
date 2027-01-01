import concurrent.futures
import fnmatch
import multiprocessing
import json
import os
import stat
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from companion.memory import MemoryStore
from core.json_file_store import atomic_write_json, file_lock


def _append_memory_entries_in_process(path: str, worker: int, count: int) -> None:
    """Spawn-safe writer used to verify cross-process store serialization."""
    store = MemoryStore(Path(path))
    for index in range(count):
        store.add(f"process-{worker}-item-{index}")


def _crash_while_holding_file_lock(path: str, acquired) -> None:
    """Exit without releasing the lock explicitly to model abrupt process death."""
    with file_lock(path):
        acquired.set()
        os._exit(17)


class JsonFileStoreTests(unittest.TestCase):
    def test_atomic_write_creates_private_valid_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "state.json"
            atomic_write_json(path, {"value": 3})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"value": 3})
            self.assertFalse(list(path.parent.glob("*.tmp")))
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_atomic_write_fsync_failure_preserves_previous_file_and_cleans_temp(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text(json.dumps({"stable": True}), encoding="utf-8")

            with patch("core.json_file_store.os.fsync", side_effect=OSError("simulated I/O failure")):
                with self.assertRaises(OSError):
                    atomic_write_json(path, {"replacement": True})

            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"stable": True},
            )
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

    @unittest.skipUnless(os.name == "posix", "POSIX descriptor semantics")
    def test_fchmod_failure_closes_raw_descriptor_and_removes_temp_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            opened = []

            def fail_fchmod(descriptor, mode):
                opened.append(descriptor)
                raise PermissionError("simulated chmod denial")

            with patch("core.json_file_store.os.fchmod", side_effect=fail_fchmod):
                with self.assertRaises(PermissionError):
                    atomic_write_json(path, {"value": "not committed"})

            self.assertEqual(len(opened), 1)
            with self.assertRaises(OSError):
                os.fstat(opened[0])
            self.assertEqual(list(path.parent.glob("*.tmp")), [])
            self.assertFalse(path.exists())

    def test_atomic_replace_permission_failure_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text(json.dumps({"stable": True}), encoding="utf-8")

            with patch(
                "core.json_file_store.os.replace",
                side_effect=PermissionError("simulated permission denial"),
            ):
                with self.assertRaises(PermissionError):
                    atomic_write_json(path, {"replacement": True})

            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"stable": True},
            )
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_file_lock_is_reentrant_within_same_thread(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            with file_lock(path):
                with file_lock(path):
                    atomic_write_json(path, {"nested": True})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"nested": True},
            )

    def test_process_crash_releases_cross_process_store_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            context = multiprocessing.get_context("spawn")
            acquired = context.Event()
            process = context.Process(
                target=_crash_while_holding_file_lock,
                args=(str(path), acquired),
            )
            process.start()
            try:
                self.assertTrue(acquired.wait(timeout=20), "child did not acquire store lock")
                process.join(timeout=20)
                self.assertFalse(process.is_alive(), "crashed lock holder did not exit")
                self.assertEqual(process.exitcode, 17)
                # The OS must release the advisory lock when the process dies;
                # the next writer can safely enter the transaction boundary.
                with file_lock(path):
                    atomic_write_json(path, {"recovered": True})
                self.assertEqual(
                    json.loads(path.read_text(encoding="utf-8")),
                    {"recovered": True},
                )
            finally:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)

    def test_memory_add_surfaces_persistence_failure_without_reporting_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            store = MemoryStore(path)
            store.add("previously committed entry")

            with patch(
                "companion.memory.atomic_write_json",
                side_effect=OSError("simulated disk full"),
            ):
                with self.assertRaisesRegex(OSError, "simulated disk full"):
                    store.add("must not be reported as saved")

            self.assertEqual(
                [entry["text"] for entry in store.list(limit=10)],
                ["previously committed entry"],
            )

    def test_independent_memory_instances_do_not_lose_concurrent_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"

            def append_batch(batch):
                store = MemoryStore(path)
                for index in range(20):
                    store.add(f"batch-{batch}-item-{index}")

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(append_batch, range(6)))

            entries = MemoryStore(path).list(limit=200)
            self.assertEqual(len(entries), 120)
            self.assertEqual(len({item["id"] for item in entries}), 120)

    def test_independent_processes_do_not_lose_concurrent_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            context = multiprocessing.get_context("spawn")
            workers, entries_per_worker = 4, 12
            processes = [
                context.Process(
                    target=_append_memory_entries_in_process,
                    args=(str(path), worker, entries_per_worker),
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
                        self.fail("memory writer process did not finish")
                    self.assertEqual(process.exitcode, 0)
            finally:
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                        process.join(timeout=5)

            entries = MemoryStore(path).list(limit=workers * entries_per_worker)
            self.assertEqual(len(entries), workers * entries_per_worker)
            self.assertEqual(
                len({item["id"] for item in entries}),
                workers * entries_per_worker,
            )
            self.assertEqual(
                {item["text"] for item in entries},
                {
                    f"process-{worker}-item-{index}"
                    for worker in range(workers)
                    for index in range(entries_per_worker)
                },
            )

    @unittest.skipUnless(os.name == "posix", "POSIX symlink semantics")
    def test_lock_file_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            target.write_text("untouched", encoding="utf-8")
            lock = Path(directory) / "state.json.lock"
            lock.symlink_to(target)
            with self.assertRaises((OSError, RuntimeError)):
                with file_lock(Path(directory) / "state.json"):
                    self.fail("symlink lock must not be followed")
            self.assertEqual(target.read_text(encoding="utf-8"), "untouched")

    def test_gitignore_excludes_local_transaction_and_sqlite_artifacts(self):
        root = Path(__file__).resolve().parents[1]
        patterns = [
            line.strip() for line in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        artifacts = (
            "yuki_memory.json.lock",
            "yuki_auth.sqlite3",
            "auth.sqlite3-wal",
            "auth.sqlite3-shm",
        )
        for artifact in artifacts:
            self.assertTrue(
                any(fnmatch.fnmatch(artifact, pattern) for pattern in patterns),
                f"{artifact} is not covered by .gitignore",
            )


if __name__ == "__main__":
    unittest.main()
