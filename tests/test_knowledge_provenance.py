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

    def test_changed_source_is_excluded_until_reindexed(self):
        source = self.workspace / "mutable.md"
        source.write_text("Original owner scoped knowledge.", encoding="utf-8")
        first = self.indexer.index_file("mutable.md", workspace=self.workspace)
        source.write_text("Updated owner scoped knowledge.", encoding="utf-8")

        stale = self.indexer.retrieve_evidence("owner scoped knowledge", workspace=self.workspace)
        second = self.indexer.index_file("mutable.md", workspace=self.workspace)
        current = self.indexer.retrieve_evidence("updated owner scoped knowledge", workspace=self.workspace)

        self.assertEqual(stale, [])
        self.assertEqual(second["status"], "indexed")
        self.assertNotEqual(second["records"][0]["memory_id"], first["records"][0]["memory_id"])
        self.assertEqual(len(current), 1)
        self.assertIn("Updated", current[0]["content"])

    def test_unchanged_source_is_not_duplicated(self):
        source = self.workspace / "stable.md"
        source.write_text("Stable knowledge for owner scoped execution.", encoding="utf-8")
        first = self.indexer.index_file("stable.md", workspace=self.workspace)
        second = self.indexer.index_file("stable.md", workspace=self.workspace)

        self.assertEqual(first["status"], "indexed")
        self.assertEqual(second["status"], "unchanged")
        self.assertEqual(second["chunks_indexed"], 0)

    def test_removed_source_keeps_history_but_is_not_retrievable(self):
        source = self.workspace / "remove.md"
        source.write_text("Knowledge that should be removed from active retrieval.", encoding="utf-8")
        indexed = self.indexer.index_file("remove.md", workspace=self.workspace)

        result = self.indexer.remove_source("remove.md", workspace=self.workspace)
        evidence = self.indexer.retrieve_evidence("knowledge removed active retrieval", workspace=self.workspace)
        registry = self.indexer._load_registry(self.workspace / ".yuki" / "knowledge_sources.json")

        self.assertEqual(result["status"], "removed")
        self.assertEqual(result["records_retained"], indexed["chunks_indexed"])
        self.assertEqual(evidence, [])
        self.assertEqual(registry["sources"]["remove.md"]["status"], "removed")
        self.assertEqual(registry["history"][-1]["event"], "removed")


if __name__ == "__main__":
    unittest.main()
