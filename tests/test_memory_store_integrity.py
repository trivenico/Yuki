import json
import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryStore


class MemoryStoreIntegrityTests(unittest.TestCase):
    def test_rejects_non_text_note_before_listing_or_retrieval(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            path.write_text(json.dumps([{
                "id": "note-1",
                "created_at": "2026-12-14T00:00:00+00:00",
                "category": "note",
                "provenance": "owner_explicit",
                "text": {"unexpected": "object"},
            }]), encoding="utf-8")
            store = MemoryStore(path)
            with self.assertRaisesRegex(RuntimeError, "invalid note text"):
                store.list()
            with self.assertRaisesRegex(RuntimeError, "invalid note text"):
                store.context_entries(query="unexpected")

    def test_rejects_duplicate_ids_and_invalid_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            item = {
                "id": "duplicate",
                "created_at": "2026-12-14T00:00:00+00:00",
                "category": "note",
                "provenance": "owner_explicit",
                "text": "A valid note",
            }
            path.write_text(json.dumps([item, item]), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "duplicate entry ID"):
                MemoryStore(path).list()
            item["id"] = "unique"
            item["category"] = "system"
            path.write_text(json.dumps([item]), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "invalid note category"):
                MemoryStore(path).list()

    def test_rejects_duplicate_json_keys_and_nonstandard_constants(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            path.write_text(
                '[{"id":"note-1","id":"note-2","created_at":"now","text":"note"}]',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                MemoryStore(path).list()
            path.write_text('[NaN]', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                MemoryStore(path).list()

    def test_rejects_memory_file_over_size_limit_before_json_parsing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            path.write_bytes(b" " * (MemoryStore.MAX_FILE_BYTES + 1))
            with self.assertRaisesRegex(RuntimeError, "maximum supported size"):
                MemoryStore(path).list()

    def test_rejects_invalid_utf8_without_overwriting_original_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            original = b"\xff\xfe"
            path.write_bytes(original)
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                MemoryStore(path).list()
            self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
