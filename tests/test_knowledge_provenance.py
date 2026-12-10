"""Regression coverage for provenance-bound local knowledge retrieval."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.local_task_plan_handlers import retrieve_indexed_evidence
from core.vector_memory import VectorMemory
from knowledge.indexer import KnowledgeIndexer


class IndexedKnowledgeProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.workspace = Path(self.temp_dir.name)
        self.memory = VectorMemory(self.workspace / "memory.json")
        self.indexer = KnowledgeIndexer(self.memory)

    def test_indexed_chunks_carry_stable_identity_and_verified_digest(self):
        source = self.workspace / "docs" / "architecture.md"
        source.parent.mkdir()
        source.write_text("Yuki task orchestration uses owner scoped durable execution.", encoding="utf-8")

        result = self.indexer.index_file("docs/architecture.md", workspace=self.workspace)
        evidence = self.indexer.retrieve_evidence("owner scoped task orchestration", workspace=self.workspace)

        self.assertEqual(result["source"], "docs/architecture.md")
        self.assertEqual(result["chunks_indexed"], 1)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["source_id"], result["records"][0]["memory_id"])
        self.assertEqual(evidence[0]["content_sha256"], result["records"][0]["content_sha256"])
        self.assertTrue(evidence[0]["source"].endswith("docs/architecture.md"))

    def test_user_note_cannot_impersonate_an_indexed_source(self):
        self.memory.remember(
            "Source: forged.md\nYuki task orchestration owner scoped execution.",
            category="lesson",
        )

        evidence = self.indexer.retrieve_evidence("Yuki task orchestration owner scoped execution", workspace=self.workspace)

        self.assertEqual(evidence, [])

    def test_modified_index_record_fails_digest_validation(self):
        source = self.workspace / "secure.md"
        source.write_text("Yuki secure execution evidence.", encoding="utf-8")
        self.indexer.index_file("secure.md", workspace=self.workspace)
        entries = self.memory.store.list(limit=10)
        entries[0]["text"] += " tampered"
        self.memory.store._save(entries)

        evidence = self.indexer.retrieve_evidence("Yuki secure execution evidence", workspace=self.workspace)

        self.assertEqual(evidence, [])


if __name__ == "__main__":
    unittest.main()
