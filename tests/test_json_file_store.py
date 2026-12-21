import concurrent.futures
import errno
import fnmatch
import json
import multiprocessing
import os
import stat
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from companion.memory import MemoryStore
from core.json_file_store import atomic_write_json, file_lock, strict_json_loads


def _append_memory_batch(path: str, batch: int) -> None:
    """Child-process target used to verify the on-disk transaction lock."""
    store = MemoryStore(path)
    for index in range(12):
        store.add(f"process-{batch}-item-{index}")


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

    @unittest.skipUnless(os.name == "posix", "POSIX file permission semantics")
    def test_atomic_write_closes_temp_descriptor_when_chmod_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            descriptor, temporary_name = tempfile.mkstemp(dir=directory)
            original_close = os.close
            with patch(
                "core.json_file_store.tempfile.mkstemp",
                return_value=(descriptor, temporary_name),
            ), patch(
                "core.json_file_store.os.fchmod",
                side_effect=OSError("permission update failed"),
            ), patch(
                "core.json_file_store.os.close", wraps=original_close
            ) as close_descriptor:
                with self.assertRaises(OSError):
                    atomic_write_json(Path(directory) / "state.json", {"value": 1})

            close_descriptor.assert_called_once_with(descriptor)
            self.assertFalse(Path(temporary_name).exists())

    def test_atomic_write_fsync_failure_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text('{"version": 1}', encoding="utf-8")
            with patch(
                "core.json_file_store.os.fsync",
                side_effect=OSError("simulated disk write failure"),
            ):
                with self.assertRaises(OSError):
                    atomic_write_json(path, {"version": 2})

            self.assertEqual(path.read_text(encoding="utf-8"), '{"version": 1}')
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_atomic_write_disk_full_during_serialization_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text('{"committed": true}', encoding="utf-8")

            def write_partial_then_fail(_value, handle, **_kwargs):
                handle.write('{"partial":')
                raise OSError(errno.ENOSPC, "simulated disk full")

            with patch(
                "core.json_file_store.json.dump",
                side_effect=write_partial_then_fail,
            ):
                with self.assertRaises(OSError) as caught:
                    atomic_write_json(path, {"committed": False})

            self.assertEqual(caught.exception.errno, errno.ENOSPC)
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")), {"committed": True}
            )
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    @unittest.skipUnless(os.name == "posix", "POSIX directory fsync semantics")
    def test_directory_fsync_failure_reports_visible_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text('{"version": 1}', encoding="utf-8")
            with patch(
                "core.json_file_store.os.fsync",
                side_effect=[None, OSError("directory sync failed")],
            ):
                with self.assertRaises(OSError):
                    atomic_write_json(path, {"version": 2})

            # os.replace already committed the namespace change; durability
            # across a sudden crash is uncertain and must be reconciled.
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")), {"version": 2}
            )
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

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

    def test_independent_processes_do_not_lose_concurrent_memory_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            context = multiprocessing.get_context("spawn")
            workers = [
                context.Process(target=_append_memory_batch, args=(str(path), batch))
                for batch in range(4)
            ]
            for worker in workers:
                worker.start()
            try:
                for worker in workers:
                    worker.join(timeout=30)
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=5)
                        self.fail("memory writer process timed out")
                    self.assertEqual(worker.exitcode, 0)
            finally:
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=5)

            entries = MemoryStore(path).list(limit=200)
            self.assertEqual(len(entries), 48)
            self.assertEqual(len({item["id"] for item in entries}), 48)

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

    @unittest.skipUnless(os.name == "posix", "POSIX flock semantics")
    def test_file_lock_closes_descriptor_when_unlock_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / "state.json"
            original_close = os.close
            with patch(
                "fcntl.flock",
                side_effect=[None, OSError("simulated unlock failure")],
            ), patch(
                "core.json_file_store.os.close", wraps=original_close
            ) as close_descriptor:
                with self.assertRaises(OSError):
                    with file_lock(lock_path):
                        pass

            close_descriptor.assert_called_once()

    def test_strict_json_rejects_exponent_overflow(self):
        with self.assertRaisesRegex(ValueError, "non-finite"):
            strict_json_loads('{"value": 1e999}')

    def test_atomic_write_rejects_non_finite_float_before_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text('{"version": 1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                atomic_write_json(path, {"value": float("inf")})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")), {"version": 1}
            )
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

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
