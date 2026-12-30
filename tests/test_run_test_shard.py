from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts.run_test_shard import partition_test_files


class TestTestShardPartitioning(unittest.TestCase):
    def test_every_file_is_assigned_exactly_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = []
            for index, size in enumerate((10, 90, 20, 80, 30, 70, 40, 60, 50)):
                path = root / f"test_{index}.py"
                path.write_bytes(b"x" * size)
                files.append(path)

            shards = partition_test_files(files, 4)

            flattened = [path for shard in shards for path in shard]
            self.assertCountEqual(flattened, files)
            self.assertEqual(len(flattened), len(set(flattened)))
            self.assertTrue(all(shards))

    def test_partition_is_deterministic_for_different_input_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = []
            for index, size in enumerate((5, 40, 15, 30, 20, 10)):
                path = root / f"test_{index}.py"
                path.write_bytes(b"x" * size)
                files.append(path)

            first = partition_test_files(files, 3)
            second = partition_test_files(reversed(files), 3)
            self.assertEqual(first, second)

    def test_balances_file_sizes_better_than_naive_contiguous_slicing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sizes = (100, 90, 80, 70, 60, 50, 40, 30)
            files = []
            for index, size in enumerate(sizes):
                path = root / f"test_{index}.py"
                path.write_bytes(b"x" * size)
                files.append(path)

            shards = partition_test_files(files, 4)
            loads = [sum(path.stat().st_size for path in shard) for shard in shards]
            self.assertLessEqual(max(loads) - min(loads), 40)

    def test_rejects_invalid_shard_count_and_duplicate_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test_one.py"
            path.write_text("pass", encoding="utf-8")
            with self.assertRaises(ValueError):
                partition_test_files([path], 0)
            with self.assertRaises(ValueError):
                partition_test_files([path, path], 2)


if __name__ == "__main__":
    unittest.main()
