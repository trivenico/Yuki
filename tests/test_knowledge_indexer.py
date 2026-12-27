import tempfile
import unittest
from pathlib import Path

from knowledge.indexer import KnowledgeIndexer


class MemoryStub:
    def __init__(self):
        self.entries = []

    def remember(self, text, *, category):
        self.entries.append((text, category))
        return {"id": "memory-" + str(len(self.entries))}


class KnowledgeIndexerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.memory = MemoryStub()
        self.indexer = KnowledgeIndexer(self.memory)

    def tearDown(self):
        self.temp.cleanup()

    def test_indexes_supported_workspace_file_in_bounded_chunks(self):
        source = self.root / "notes.md"
        source.write_text("x" * 6500, encoding="utf-8")
        result = self.indexer.index_file(source, workspace=self.root)
        self.assertEqual(result["chunks_indexed"], 3)
        self.assertEqual([len(item[0].split("\n", 1)[1]) for item in self.memory.entries], [3000, 3000, 500])
        self.assertTrue(all(category == "lesson" for _, category in self.memory.entries))

    def test_caps_indexing_at_ten_chunks_even_for_larger_valid_source(self):
        source = self.root / "long-notes.md"
        source.write_text("y" * (self.indexer.MAX_CHUNKS * self.indexer.CHUNK_CHARS + 5000), encoding="utf-8")
        result = self.indexer.index_file(source, workspace=self.root)
        self.assertEqual(result["chunks_indexed"], self.indexer.MAX_CHUNKS)
        self.assertEqual(len(self.memory.entries), self.indexer.MAX_CHUNKS)
        self.assertTrue(all(len(text.split("\\n", 1)[1]) == self.indexer.CHUNK_CHARS for text, _ in self.memory.entries))
    def test_rejects_caller_supplied_symlink(self):
        target = self.root / "target.txt"
        target.write_text("private content", encoding="utf-8")
        link = self.root / "link.txt"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are unavailable")
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            self.indexer.index_file(link, workspace=self.root)
        self.assertEqual(self.memory.entries, [])

    def test_rejects_hard_linked_workspace_source(self):
        import os
        source = self.root.parent / (self.root.name + "-outside-hardlink-target.txt")
        alias = self.root / "inside-workspace.txt"
        source.write_text("private content", encoding="utf-8")
        try:
            try:
                os.link(source, alias)
            except (OSError, NotImplementedError):
                self.skipTest("hard links are unavailable")
            with self.assertRaisesRegex(ValueError, "must not be hard-linked"):
                self.indexer.index_file(alias, workspace=self.root)
            self.assertEqual(self.memory.entries, [])
        finally:
            source.unlink(missing_ok=True)

    def test_rejects_files_outside_workspace(self):
        outside = self.root.parent / (self.root.name + "-outside.txt")
        outside.write_text("outside", encoding="utf-8")
        try:
            with self.assertRaisesRegex(ValueError, "inside the configured workspace"):
                self.indexer.index_file(outside, workspace=self.root)
        finally:
            outside.unlink(missing_ok=True)

    def test_rejects_oversized_file_before_indexing(self):
        source = self.root / "large.txt"
        source.write_bytes(b"x" * (self.indexer.MAX_FILE_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "500 KB"):
            self.indexer.index_file(source, workspace=self.root)
        self.assertEqual(self.memory.entries, [])

    def test_rejects_unsupported_and_empty_files(self):
        unsupported = self.root / "notes.bin"
        unsupported.write_bytes(b"data")
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            self.indexer.index_file(unsupported, workspace=self.root)
        empty = self.root / "empty.txt"
        empty.write_text("  ", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "empty"):
            self.indexer.index_file(empty, workspace=self.root)
        self.assertEqual(self.memory.entries, [])


if __name__ == "__main__":
    unittest.main()