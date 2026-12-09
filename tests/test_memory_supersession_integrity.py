import json
import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryStore


class MemorySupersessionIntegrityTests(unittest.TestCase):
    def test_missing_supersession_target_is_preserved_as_dangling_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            store = MemoryStore(path)
            item = store.add("A retained historical fact")
            raw = store.export_all()
            raw[0]["superseded_by"] = "deleted-memory-id"
            store._save(raw)
            self.assertEqual(store.get(item["id"])["superseded_by"], "deleted-memory-id")

    def test_non_reciprocal_supersession_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            store = MemoryStore(path)
            old = store.add("Old")
            new = store.add("New")
            raw = store.export_all()
            raw[0]["superseded_by"] = new["id"]
            store._save(raw)
            with self.assertRaisesRegex(RuntimeError, "non-reciprocal"):
                store.list()

    def test_circular_supersession_chain_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            store = MemoryStore(path)
            first = store.add("First")
            second = store.add("Second")
            raw = store.export_all()
            raw[0]["superseded_by"] = second["id"]
            raw[1]["supersedes"] = first["id"]
            raw[1]["superseded_by"] = first["id"]
            raw[0]["supersedes"] = second["id"]
            store._save(raw)
            with self.assertRaisesRegex(RuntimeError, "circular"):
                store.list()

    def test_duplicate_memory_ids_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            store = MemoryStore(path)
            item = store.add("One")
            store._save([item, dict(item, text="Duplicate ID")])
            with self.assertRaisesRegex(RuntimeError, "duplicate memory identifiers"):
                store.list()


if __name__ == "__main__":
    unittest.main()
