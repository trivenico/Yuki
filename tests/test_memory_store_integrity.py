import json
import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryConsentStore, MemoryStore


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
            original = bytes((0xff, 0xfe))
            path.write_bytes(original)
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                MemoryStore(path).list()
            self.assertEqual(path.read_bytes(), original)



class MemoryConsentStoreIntegrityTests(unittest.TestCase):
    def test_rejects_duplicate_keys_nonstandard_constants_and_invalid_owner_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "consent.json"
            key = "a" * 64
            path.write_text('{"' + key + '":false,"' + key + '":true}', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                MemoryConsentStore(path).is_enabled("owner")
            path.write_text('{"' + key + '":NaN}', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                MemoryConsentStore(path).is_enabled("owner")
            path.write_text('{"not-a-hash":true}', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "invalid structure"):
                MemoryConsentStore(path).is_enabled("owner")

    def test_rejects_oversized_and_invalid_utf8_consent_files_without_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "consent.json"
            original = bytes((0xff, 0xfe))
            path.write_bytes(original)
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                MemoryConsentStore(path).is_enabled("owner")
            self.assertEqual(path.read_bytes(), original)
            path.write_bytes(b" " * (MemoryConsentStore.MAX_FILE_BYTES + 1))
            with self.assertRaisesRegex(RuntimeError, "maximum supported size"):
                MemoryConsentStore(path).is_enabled("owner")

    def test_valid_consent_round_trips_and_defaults_to_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryConsentStore(Path(directory) / "consent.json")
            self.assertFalse(store.is_enabled("owner"))
            store.set_enabled("owner", True)
            self.assertTrue(store.is_enabled("owner"))
            self.assertFalse(store.is_enabled("another-owner"))


if __name__ == "__main__":
    unittest.main()


class MemoryStoreLinkSafetyTests(unittest.TestCase):
    def test_memory_store_rejects_final_symlink_without_reading_target(self):
        import os
        if os.name != "posix":
            self.skipTest("POSIX symlink test")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target.json"
            target.write_text("[]", encoding="utf-8")
            link = root / "memory.json"
            link.symlink_to(target)
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                MemoryStore(link).list()
            self.assertEqual(target.read_text(encoding="utf-8"), "[]")

    def test_consent_store_rejects_final_symlink_without_reading_target(self):
        import os
        if os.name != "posix":
            self.skipTest("POSIX symlink test")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target.json"
            target.write_text("{}", encoding="utf-8")
            link = root / "consent.json"
            link.symlink_to(target)
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                MemoryConsentStore(link).is_enabled("owner")
            self.assertEqual(target.read_text(encoding="utf-8"), "{}")
