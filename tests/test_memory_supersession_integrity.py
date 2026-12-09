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

    def test_supersede_rejects_cycle_and_keeps_existing_chain_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            first = store.add("First")
            second = store.add("Second")
            third = store.add("Third")
            store.supersede(first["id"], second["id"])
            store.supersede(second["id"], third["id"])
            with self.assertRaisesRegex(ValueError, "circular"):
                store.supersede(third["id"], first["id"])
            self.assertEqual(store.get(first["id"])["superseded_by"], second["id"])
            self.assertEqual(store.get(third["id"])["supersedes"], second["id"])

    def test_noncanonical_persisted_ids_and_lineage_are_rejected(self):
        for field, value in (
            ("id", " padded-id"),
            ("id", "bad\\x00id"),
            ("supersedes", " padded-reference"),
            ("superseded_by", "bad\\x7freference"),
        ):
            with self.subTest(field=field, value=value), tempfile.TemporaryDirectory() as directory:
                store = MemoryStore(Path(directory) / "memory.json")
                item = store.add("A valid fact")
                raw = store.export_all()
                raw[0][field] = value
                store._save(raw)
                with self.assertRaisesRegex(RuntimeError, "noncanonical|invalid supersession"):
                    store.list()

    def test_supersede_rejects_noncanonical_identifiers(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            old = store.add("Old")
            new = store.add("New")
            for malformed in (" " + old["id"], new["id"] + " ", "bad\\x00id", "bad\\x7fid"):
                with self.subTest(identifier=malformed):
                    with self.assertRaises(ValueError):
                        store.supersede(malformed, new["id"])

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
