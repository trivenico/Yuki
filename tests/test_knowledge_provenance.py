"""Regression coverage for provenance-bound local knowledge retrieval."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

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
        self.assertTrue(evidence[0]["content"].startswith("Pages: 1-1\n"))

    def test_conversation_context_result_preserves_source_page_and_hash_claim(self):
        source = self.workspace / "manual.md"
        source.write_text("The Yuki runtime keeps durable tasks owner scoped.", encoding="utf-8")
        self.indexer.index_file("manual.md", workspace=self.workspace)

        result = self.indexer.retrieve_context_result(
            "durable tasks owner scoped", workspace=self.workspace, max_chars=2000,
        )

        self.assertEqual(result.source, "workspace_knowledge")
        import json
        records = json.loads(result.rendered_text)
        self.assertEqual(records[0]["source"], "workspace-index:manual.md")
        self.assertEqual(records[0]["page_start"], 1)
        self.assertEqual(records[0]["page_end"], 1)
        self.assertEqual(records[0]["source_record_id"], result.claims[0]["source_record_id"])
        self.assertEqual(len(result.claims), 1)
        self.assertEqual(result.claims[0]["claim_key"][:6], "chunk_")
        self.assertEqual(len(result.claims[0]["claim_value"]), 64)
        self.assertTrue(result.claims[0]["claim_value"].startswith(result.claims[0]["claim_key"][6:]))
        self.assertIn("pages 1-1", result.claims[0]["text"])
        from core.conversation_service import _validate_provider_claim_bindings
        _validate_provider_claim_bindings([result])

    def test_removed_or_modified_source_is_not_returned_as_conversation_context(self):
        source = self.workspace / "manual.md"
        source.write_text("Owner scoped document evidence.", encoding="utf-8")
        self.indexer.index_file("manual.md", workspace=self.workspace)
        source.write_text("Changed document content.", encoding="utf-8")

        result = self.indexer.retrieve_context_result(
            "owner scoped document evidence", workspace=self.workspace, max_chars=2000,
        )

        self.assertIsNone(result)

    def test_oversized_source_is_rejected_without_partial_indexing(self):
        source = self.workspace / "large.md"
        source.write_text("x" * (KnowledgeIndexer.MAX_INDEXED_TEXT_CHARS + 1), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "nothing was indexed"):
            self.indexer.index_file("large.md", workspace=self.workspace)

        registry_path = self.workspace / ".yuki" / "knowledge_sources.json"
        registry = self.indexer._load_registry(registry_path)
        self.assertNotIn("large.md", registry["sources"])
        self.assertEqual(self.memory.store.export_all(), [])

    def test_untrusted_memory_notes_cannot_crowd_out_active_indexed_candidates(self):
        source = self.workspace / "architecture.md"
        source.write_text(
            "Yuki durable knowledge retrieval uses owner scoped evidence.",
            encoding="utf-8",
        )
        indexed = self.indexer.index_file("architecture.md", workspace=self.workspace)
        active_id = indexed["records"][0]["memory_id"]

        # These newer, highly similar owner notes previously occupied the
        # top-20 search window before the indexer applied its source allowlist.
        for number in range(25):
            self.memory.remember(
                f"Yuki durable knowledge retrieval owner scoped evidence decoy {number}.",
                category="lesson",
            )

        evidence = self.indexer.retrieve_evidence(
            "Yuki durable knowledge retrieval owner scoped evidence",
            workspace=self.workspace,
        )

        self.assertEqual([item["source_id"] for item in evidence], [active_id])
        self.assertTrue(evidence[0]["source"].endswith("architecture.md"))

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

    def test_reconcile_marks_changed_sources_stale_and_records_orphans(self):
        source = self.workspace / "reconcile.md"
        source.write_text("Registered knowledge for reconciliation.", encoding="utf-8")
        self.indexer.index_file("reconcile.md", workspace=self.workspace)
        self.memory.remember(
            "Source: interrupted.md\nOrphaned imported knowledge.",
            category="lesson", provenance="imported",
            claim_key="knowledge_chunk_sha256",
            claim_value="a" * 64,
        )
        source.write_text("Changed after indexing.", encoding="utf-8")

        result = self.indexer.reconcile(workspace=self.workspace)
        registry = self.indexer._load_registry(self.workspace / ".yuki" / "knowledge_sources.json")

        self.assertEqual(result["stale_sources"], ["reconcile.md"])
        self.assertEqual(result["orphaned_records"], 1)
        self.assertEqual(registry["sources"]["reconcile.md"]["status"], "stale")
        self.assertTrue(any(item["event"] == "orphaned_records" for item in registry["history"]))

    def test_registry_recovery_quarantines_sources_until_reindexed(self):
        source = self.workspace / "recover.md"
        source.write_text("First registry snapshot content.", encoding="utf-8")
        self.indexer.index_file("recover.md", workspace=self.workspace)
        source.write_text("Second registry snapshot content.", encoding="utf-8")
        self.indexer.index_file("recover.md", workspace=self.workspace)
        registry_path = self.workspace / ".yuki" / "knowledge_sources.json"
        registry_path.write_text("{corrupt", encoding="utf-8")

        result = self.indexer.recover_registry(workspace=self.workspace)
        restored = self.indexer._load_registry(registry_path)
        evidence = self.indexer.retrieve_evidence("First registry snapshot content", workspace=self.workspace)

        self.assertEqual(result["status"], "recovered_fail_closed")
        self.assertEqual(restored["sources"]["recover.md"]["status"], "recovery_review")
        self.assertEqual(evidence, [])

    def test_reconcile_quarantines_source_with_missing_memory_chunk(self):
        source = self.workspace / "partial.md"
        source.write_text("Knowledge split across indexed chunks. " * 200, encoding="utf-8")
        indexed = self.indexer.index_file("partial.md", workspace=self.workspace)
        self.assertGreater(len(indexed["records"]), 1)
        self.memory.store.delete(indexed["records"][0]["memory_id"])

        result = self.indexer.reconcile(workspace=self.workspace)
        registry = self.indexer._load_registry(self.workspace / ".yuki" / "knowledge_sources.json")
        evidence = self.indexer.retrieve_evidence("knowledge indexed chunks", workspace=self.workspace)

        self.assertEqual(result["stale_sources"], ["partial.md"])
        self.assertEqual(registry["sources"]["partial.md"]["status"], "stale")
        self.assertEqual(evidence, [])

    def test_retrieval_rejects_entire_source_when_one_chunk_is_tampered(self):
        source = self.workspace / "tampered.md"
        source.write_text("A chunked source with enough repeated content. " * 180, encoding="utf-8")
        indexed = self.indexer.index_file("tampered.md", workspace=self.workspace)
        self.assertGreater(len(indexed["records"]), 1)
        entries = self.memory.store.export_all()
        target_id = indexed["records"][0]["memory_id"]
        for entry in entries:
            if entry["id"] == target_id:
                entry["text"] += " tampered"
        self.memory.store._save(entries)

        evidence = self.indexer.retrieve_evidence("chunked source repeated content", workspace=self.workspace)

        self.assertEqual(evidence, [])

    def test_health_status_reports_active_source_and_valid_backup(self):
        source = self.workspace / "healthy.md"
        source.write_text("Healthy registered knowledge.", encoding="utf-8")
        self.indexer.index_file("healthy.md", workspace=self.workspace)

        first = self.indexer.health_status(workspace=self.workspace)
        self.assertEqual(first["status"], "healthy")
        self.assertEqual(first["sources"]["active"], 1)
        self.assertEqual(first["backup"], "missing")

        source.write_text("Healthy registered knowledge updated.", encoding="utf-8")
        self.indexer.index_file("healthy.md", workspace=self.workspace)
        second = self.indexer.health_status(workspace=self.workspace)
        self.assertEqual(second["backup"], "valid")
        self.assertEqual(second["orphaned_records"], 0)

    def test_health_status_reports_changed_sources_and_orphans(self):
        source = self.workspace / "health-stale.md"
        source.write_text("Knowledge before health inspection.", encoding="utf-8")
        self.indexer.index_file("health-stale.md", workspace=self.workspace)
        source.write_text("Knowledge changed after indexing.", encoding="utf-8")
        self.memory.remember(
            "Source: unregistered.md\nOrphan knowledge.",
            category="lesson", provenance="imported",
            claim_key="knowledge_chunk_sha256", claim_value="b" * 64,
        )

        report = self.indexer.health_status(workspace=self.workspace)

        self.assertEqual(report["status"], "degraded")
        self.assertEqual(report["sources"]["stale"], 1)
        self.assertEqual(report["orphaned_records"], 1)
        self.assertEqual(report["stale_sources"], ["health-stale.md"])

    def test_health_status_reports_corrupt_registry_without_overwriting_it(self):
        state_dir = self.workspace / ".yuki"
        state_dir.mkdir()
        registry = state_dir / "knowledge_sources.json"
        registry.write_text("{broken", encoding="utf-8")

        report = self.indexer.health_status(workspace=self.workspace)

        self.assertEqual(report["status"], "degraded")
        self.assertEqual(report["registry"], "invalid")
        self.assertEqual(registry.read_text(encoding="utf-8"), "{broken")


if __name__ == "__main__":
    unittest.main()
