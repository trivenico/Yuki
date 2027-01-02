"""Owner-scoped memory lifecycle and erasure tests."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService


class OwnerMemoryServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.owner = SimpleNamespace(user_id="owner-one")
        self.other = SimpleNamespace(user_id="owner-two")
        self.service = OwnerMemoryService(
            root / "memory",
            MemoryConsentStore(root / "memory-consent.json"),
        )

    def test_owner_id_with_surrounding_whitespace_is_rejected(self):
        ambiguous_owner = SimpleNamespace(user_id=" owner-one ")
        with self.assertRaisesRegex(PermissionError, "verified_authenticated_user_required"):
            self.service.status(ambiguous_owner)

    def test_new_owner_memory_records_explicit_provenance_in_storage_and_context(self):
        self.service.set_enabled(self.owner, True)
        saved = self.service.remember(
            self.owner, "The deployment checklist requires signed artifacts."
        )
        self.assertEqual(saved["provenance"], "owner_explicit")

        context = self.service.context_for_owner(
            self.owner.user_id
        ).context_entries(query="deployment signed artifacts", limit=10)
        self.assertEqual(len(context), 1)
        self.assertEqual(context[0]["id"], saved["id"])
        self.assertEqual(context[0]["provenance"], "owner_explicit")

    def test_erase_revokes_consent_before_removing_all_owner_entries(self):
        self.service.set_enabled(self.owner, True)
        first = self.service.remember(self.owner, "first private fact")
        second = self.service.remember(self.owner, "second private fact")
        self.service.set_enabled(self.other, True)
        other = self.service.remember(self.other, "other owner's fact")

        self.assertEqual(self.service.erase(self.owner), {"deleted": 2})
        self.assertEqual(self.service.status(self.owner), {"enabled": False})
        self.assertEqual(self.service.list(self.owner), [])
        self.assertEqual(self.service.list(self.other)[0]["id"], other["id"])
        self.assertNotEqual(first["id"], second["id"])
        with self.assertRaisesRegex(PermissionError, "memory_consent_required"):
            self.service.remember(self.owner, "must not be recreated")

    def test_erase_revokes_consent_even_when_memory_store_cannot_open(self):
        root = Path(self.temp.name) / "unavailable-memory"
        consent = MemoryConsentStore(Path(self.temp.name) / "unavailable-consent.json")

        def unavailable_store(_path, _owner_id):
            raise RuntimeError("encrypted memory key unavailable")

        service = OwnerMemoryService(
            root,
            consent,
            store_factory=unavailable_store,
        )
        consent.set_enabled(self.owner.user_id, True)

        with self.assertRaisesRegex(RuntimeError, "encrypted memory key unavailable"):
            service.erase(self.owner)

        self.assertEqual(service.status(self.owner), {"enabled": False})

    def test_disabling_memory_for_new_owner_does_not_create_owner_namespace(self):
        self.assertFalse(self.service.root.exists())
        self.assertEqual(self.service.set_enabled(self.owner, False), {"enabled": False})
        self.assertFalse(self.service.root.exists())
        lock_directory = self.service.consent.path.parent / ".owner-memory-lifecycle"
        self.assertTrue(lock_directory.is_dir())
        self.assertTrue(any(lock_directory.iterdir()))

    def test_owner_lifecycle_lock_path_is_stable_across_service_instances(self):
        other_service = OwnerMemoryService(
            self.service.root,
            MemoryConsentStore(self.service.consent.path),
        )
        self.assertEqual(
            self.service._lifecycle_lock_path(self.owner.user_id),
            other_service._lifecycle_lock_path(self.owner.user_id),
        )
        self.assertNotEqual(
            self.service._lifecycle_lock_path(self.owner.user_id),
            self.service._lifecycle_lock_path(self.other.user_id),
        )

    def test_lazy_context_exposes_live_consent_state_to_conversations(self):
        adapter = self.service.context_for_owner(self.owner.user_id)
        self.assertFalse(adapter.context_enabled)
        self.service.set_enabled(self.owner, True)
        self.assertTrue(adapter.context_enabled)
        self.service.set_enabled(self.owner, False)
        self.assertFalse(adapter.context_enabled)


    def test_context_guard_serializes_consent_revocation_until_turn_finishes(self):
        import threading
        adapter = self.service.context_for_owner(self.owner.user_id)
        self.service.set_enabled(self.owner, True)
        entered = threading.Event()
        revoked = threading.Event()

        def revoke():
            entered.set()
            self.service.set_enabled(self.owner, False)
            revoked.set()

        with adapter.context_guard() as enabled:
            self.assertTrue(enabled)
            thread = threading.Thread(target=revoke)
            thread.start()
            self.assertTrue(entered.wait(1))
            self.assertFalse(revoked.wait(0.05))
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(revoked.is_set())
        self.assertFalse(adapter.context_enabled)

    def test_empty_search_query_does_not_return_unrelated_saved_memory(self):
        self.service.set_enabled(self.owner, True)
        self.service.remember(self.owner, "tea is my preferred morning drink")
        adapter = self.service.context_for_owner(self.owner.user_id)
        self.assertEqual(adapter.context_entries(query="!!! I", limit=10), [])
        self.assertEqual(adapter.context_entries(query="tea morning", limit=10)[0]["text"],
                         "tea is my preferred morning drink")

    def test_lexical_retrieval_uses_bm25_term_frequency(self):
        self.service.set_enabled(self.owner, True)
        repeated = self.service.remember(
            self.owner, "deployment deployment deployment deployment reliability"
        )
        self.service.remember(self.owner, "deployment reliability")
        results = self.service.context_for_owner(
            self.owner.user_id
        ).context_entries(query="deployment", limit=2)
        self.assertEqual(results[0]["id"], repeated["id"])

    def test_lexical_retrieval_supports_unicode_memory(self):
        self.service.set_enabled(self.owner, True)
        saved = self.service.remember(self.owner, "Yuki can use 日本語 memory retrieval")
        results = self.service.context_for_owner(
            self.owner.user_id
        ).context_entries(query="日本語", limit=2)
        self.assertEqual(results[0]["id"], saved["id"])

    def test_lexical_retrieval_splits_punctuation_and_preserves_unicode(self):
        self.service.set_enabled(self.owner, True)
        saved = self.service.remember(
            self.owner, "alpha-beta deployment, 日本語 preference"
        )
        results = self.service.context_for_owner(
            self.owner.user_id
        ).context_entries(query="deployment 日本語", limit=2)
        self.assertEqual(results[0]["id"], saved["id"])

    def test_hybrid_retrieval_ranks_semantically_related_owner_memory(self):
        vectors = {
            "ship the app": (1.0, 0.0),
            "container orchestration deployment": (0.99, 0.01),
            "recipe for sourdough bread": (-1.0, 0.0),
        }
        service = OwnerMemoryService(
            Path(self.temp.name) / "semantic-memory",
            MemoryConsentStore(Path(self.temp.name) / "semantic-consent.json"),
            embedding_provider=lambda text: vectors[text],
        )
        service.set_enabled(self.owner, True)
        service.remember(self.owner, "container orchestration deployment")
        service.remember(self.owner, "recipe for sourdough bread")
        adapter = service.context_for_owner(self.owner.user_id)
        results = adapter.context_entries(query="ship the app", limit=2)
        self.assertEqual(results[0]["text"], "container orchestration deployment")

    def test_semantic_retrieval_supports_queries_without_lexical_tokens(self):
        vectors = {
            "?": (1.0, 0.0),
            "deployment and orchestration": (0.99, 0.01),
            "sourdough bread recipe": (-1.0, 0.0),
        }
        service = OwnerMemoryService(
            Path(self.temp.name) / "semantic-only-memory",
            MemoryConsentStore(Path(self.temp.name) / "semantic-only-consent.json"),
            embedding_provider=lambda text: vectors[text],
        )
        service.set_enabled(self.owner, True)
        service.remember(self.owner, "deployment and orchestration")
        service.remember(self.owner, "sourdough bread recipe")
        adapter = service.context_for_owner(self.owner.user_id)
        results = adapter.context_entries(query="?", limit=2)
        self.assertEqual(results[0]["text"], "deployment and orchestration")

    def test_embedding_provider_is_not_called_without_memory_consent(self):
        calls = []
        service = OwnerMemoryService(
            Path(self.temp.name) / "no-consent-memory",
            MemoryConsentStore(Path(self.temp.name) / "no-consent.json"),
            embedding_provider=lambda text: calls.append(text) or (1.0, 0.0),
        )
        adapter = service.context_for_owner(self.owner.user_id)
        self.assertEqual(adapter.context_entries(query="private topic"), [])
        self.assertEqual(calls, [])

    def test_invalid_embedding_fails_closed_without_partial_context(self):
        service = OwnerMemoryService(
            Path(self.temp.name) / "invalid-embedding-memory",
            MemoryConsentStore(Path(self.temp.name) / "invalid-embedding-consent.json"),
            embedding_provider=lambda text: (float("nan"), 0.0),
        )
        service.set_enabled(self.owner, True)
        service.remember(self.owner, "private memory entry")
        adapter = service.context_for_owner(self.owner.user_id)
        with self.assertRaisesRegex(ValueError, "finite numbers"):
            adapter.context_entries(query="private memory")

    def test_semantic_retrieval_handles_extreme_finite_embedding_values(self):
        vectors = {
            "query": (1e308, 1e308),
            "matching deployment memory": (1e308, 1e308),
            "unrelated recipe memory": (1e308, -1e308),
        }
        service = OwnerMemoryService(
            Path(self.temp.name) / "extreme-memory",
            MemoryConsentStore(Path(self.temp.name) / "extreme-consent.json"),
            embedding_provider=lambda text: vectors[text],
        )
        service.set_enabled(self.owner, True)
        service.remember(self.owner, "matching deployment memory")
        service.remember(self.owner, "unrelated recipe memory")
        results = service.context_for_owner(self.owner.user_id).context_entries(
            query="query", limit=2
        )
        self.assertEqual(results[0]["text"], "matching deployment memory")

    def test_semantic_retrieval_rejects_integer_embedding_overflow_cleanly(self):
        service = OwnerMemoryService(
            Path(self.temp.name) / "overflow-memory",
            MemoryConsentStore(Path(self.temp.name) / "overflow-consent.json"),
            embedding_provider=lambda _text: (10**10000, 1),
        )
        service.set_enabled(self.owner, True)
        service.remember(self.owner, "saved memory")
        with self.assertRaisesRegex(ValueError, "finite numbers"):
            service.context_for_owner(self.owner.user_id).context_entries(
                query="query", limit=1
            )

    def test_embedding_dimension_mismatch_aborts_retrieval(self):
        calls = {"count": 0}
        def embed(_text):
            calls["count"] += 1
            return (1.0, 0.0) if calls["count"] < 3 else (1.0, 0.0, 0.0)
        service = OwnerMemoryService(
            Path(self.temp.name) / "dimension-memory",
            MemoryConsentStore(Path(self.temp.name) / "dimension-consent.json"),
            embedding_provider=embed,
        )
        service.set_enabled(self.owner, True)
        service.remember(self.owner, "first stored memory")
        service.remember(self.owner, "second stored memory")
        adapter = service.context_for_owner(self.owner.user_id)
        with self.assertRaisesRegex(ValueError, "dimensions do not match"):
            adapter.context_entries(query="search memories", limit=2)

    def test_embedding_provider_failure_aborts_without_partial_results(self):
        calls = {"count": 0}
        def embed(_text):
            calls["count"] += 1
            if calls["count"] == 3:
                raise RuntimeError("embedding service unavailable")
            return (1.0, 0.0)
        service = OwnerMemoryService(
            Path(self.temp.name) / "provider-failure-memory",
            MemoryConsentStore(Path(self.temp.name) / "provider-failure-consent.json"),
            embedding_provider=embed,
        )
        service.set_enabled(self.owner, True)
        service.remember(self.owner, "first stored memory")
        service.remember(self.owner, "second stored memory")
        adapter = service.context_for_owner(self.owner.user_id)
        with self.assertRaisesRegex(RuntimeError, "embedding service unavailable"):
            adapter.context_entries(query="search memories", limit=2)

    def test_memory_insights_detect_exact_duplicates_without_mutation(self):
        self.service.set_enabled(self.owner, True)
        first = self.service.remember(self.owner, "The release pipeline uses signed artifacts.")
        second = self.service.remember(self.owner, "The release pipeline uses signed artifacts.")
        before = self.service.list(self.owner)
        findings = self.service.insights(self.owner)
        after = self.service.list(self.owner)
        self.assertEqual(after, before)
        self.assertEqual(findings[0]["kind"], "exact_duplicate")
        self.assertEqual(
            {findings[0]["left_memory_id"], findings[0]["right_memory_id"]},
            {first["id"], second["id"]},
        )
        self.assertTrue(findings[0]["requires_human_review"])

    def test_memory_insights_flag_possible_contradictions(self):
        self.service.set_enabled(self.owner, True)
        self.service.remember(self.owner, "The feature flag is enabled for production.")
        self.service.remember(self.owner, "The feature flag is disabled for production.")
        findings = self.service.insights(self.owner)
        self.assertTrue(any(item["kind"] == "possible_contradiction" for item in findings))

    def test_memory_insights_are_hidden_without_consent(self):
        self.service.set_enabled(self.owner, True)
        self.service.remember(self.owner, "A saved private memory.")
        self.service.set_enabled(self.owner, False)
        self.assertEqual(self.service.insights(self.owner), [])

    def test_memory_insights_are_owner_isolated(self):
        self.service.set_enabled(self.owner, True)
        self.service.set_enabled(self.other, True)
        self.service.remember(self.owner, "Private owner memory.")
        self.service.remember(self.other, "Private owner memory.")
        findings = self.service.insights(self.owner)
        self.assertEqual(len(findings), 0)
        self.assertEqual(self.service.insights(self.other), [])

    def test_memory_insight_limit_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "memory_insight_limit_invalid"):
            self.service.insights(self.owner, limit=0)

    def test_shared_erasure_tombstone_blocks_memory_reads_and_new_writes(self):
        from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned
        fence = OwnerErasureFence(Path(self.temp.name) / "shared-erasure.sqlite3")
        service = OwnerMemoryService(
            Path(self.temp.name) / "fenced-memory",
            MemoryConsentStore(Path(self.temp.name) / "fenced-consent.json"),
            erasure_fence=fence,
        )
        service.set_enabled(self.owner, True)
        service.remember(self.owner, "before erasure")
        fence.create_tombstone(owner_id=self.owner.user_id, request_id="erase-request")
        with self.assertRaisesRegex(OwnerErasureTombstoned, "owner_erasure_tombstone_blocks_read"):
            service.list(self.owner)
        with self.assertRaisesRegex(OwnerErasureTombstoned, "owner_erasure_tombstone_blocks_write"):
            service.remember(self.owner, "after erasure")
        with self.assertRaisesRegex(OwnerErasureTombstoned, "owner_erasure_tombstone_blocks_read"):
            service.context_for_owner(self.owner.user_id).context_entries(query="before")

    def test_memory_cleanup_remains_available_after_shared_erasure_tombstone(self):
        from core.owner_erasure_fence import OwnerErasureFence
        fence = OwnerErasureFence(Path(self.temp.name) / "cleanup-erasure.sqlite3")
        service = OwnerMemoryService(
            Path(self.temp.name) / "cleanup-memory",
            MemoryConsentStore(Path(self.temp.name) / "cleanup-consent.json"),
            erasure_fence=fence,
        )
        service.set_enabled(self.owner, True)
        service.remember(self.owner, "must be cleaned")
        fence.create_tombstone(owner_id=self.owner.user_id, request_id="cleanup-request")
        self.assertEqual(service.erase(self.owner), {"deleted": 1})
        self.assertFalse(service.consent.is_enabled(self.owner.user_id))

    def test_repeated_erase_is_idempotent(self):
        self.service.set_enabled(self.owner, True)
        self.service.remember(self.owner, "erase once")
        self.assertEqual(self.service.erase(self.owner), {"deleted": 1})
        self.assertEqual(self.service.erase(self.owner), {"deleted": 0})
        self.assertEqual(self.service.status(self.owner), {"enabled": False})


    def test_owner_context_exposes_structured_contradiction_candidates(self):
        self.service.set_enabled(self.owner, True)
        first = self.service.remember(
            self.owner, "The feature flag is enabled for production."
        )
        second = self.service.remember(
            self.owner, "The feature flag is disabled for production."
        )
        adapter = self.service.context_for_owner(self.owner.user_id)
        candidates = adapter.contradiction_candidates(min_overlap=0.5, limit=100)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(
            {candidates[0]["left_id"], candidates[0]["right_id"]},
            {first["id"], second["id"]},
        )
        self.assertIn("opposing_terms", candidates[0]["signals"])
        self.assertTrue(all("text" not in item for item in candidates))

    def test_owner_context_reports_negation_mismatch_as_structured_signal(self):
        self.service.set_enabled(self.owner, True)
        self.service.remember(self.owner, "The deployment is ready for production.")
        self.service.remember(self.owner, "The deployment is not ready for production.")
        candidates = self.service.context_for_owner(
            self.owner.user_id
        ).contradiction_candidates(min_overlap=0.5, limit=100)
        self.assertEqual(len(candidates), 1)
        self.assertIn("negation_mismatch", candidates[0]["signals"])

    def test_owner_context_contradictions_require_consent_and_are_owner_isolated(self):
        self.service.set_enabled(self.owner, True)
        self.service.set_enabled(self.other, True)
        self.service.remember(self.owner, "The feature flag is enabled for production.")
        self.service.remember(self.owner, "The feature flag is disabled for production.")
        self.service.remember(self.other, "The feature flag is enabled for production.")
        self.service.remember(self.other, "The feature flag is disabled for production.")
        own = self.service.context_for_owner(self.owner.user_id)
        other = self.service.context_for_owner(self.other.user_id)
        self.assertEqual(len(own.contradiction_candidates()), 1)
        self.assertEqual(len(other.contradiction_candidates()), 1)
        self.service.set_enabled(self.owner, False)
        self.assertEqual(own.contradiction_candidates(), [])

    def test_owner_context_contradiction_parameters_are_validated(self):
        adapter = self.service.context_for_owner(self.owner.user_id)
        for overlap in (True, -0.1, 1.1, float("nan"), float("inf")):
            with self.subTest(overlap=overlap):
                with self.assertRaisesRegex(ValueError, "memory_contradiction_overlap_invalid"):
                    adapter.contradiction_candidates(min_overlap=overlap)
        for limit in (True, 0, 101):
            with self.subTest(limit=limit):
                with self.assertRaisesRegex(ValueError, "memory_contradiction_limit_invalid"):
                    adapter.contradiction_candidates(limit=limit)


    def test_memory_context_uses_owner_scoped_contradiction_metadata(self):
        from core.memory_context import build_memory_context_system_text

        self.service.set_enabled(self.owner, True)
        self.service.remember(self.owner, "The feature flag is enabled for production.")
        self.service.remember(self.owner, "The feature flag is disabled for production.")
        adapter = self.service.context_for_owner(self.owner.user_id)
        result = build_memory_context_system_text(
            adapter, "feature flag production", max_chars=2400
        )
        self.assertIn('"conflict_status":"possible_conflict"', result)
        self.assertIn('"conflict_signals":["opposing_terms"]', result)


    def test_disabled_memory_never_opens_store_after_erasure_failure(self):
        root = Path(self.temp.name) / "failed-erasure-memory"
        consent = MemoryConsentStore(Path(self.temp.name) / "failed-erasure-consent.json")

        def unavailable_store(_path, _owner_id):
            raise RuntimeError("encrypted memory key unavailable")

        service = OwnerMemoryService(
            root,
            consent,
            store_factory=unavailable_store,
        )
        consent.set_enabled(self.owner.user_id, True)
        with self.assertRaisesRegex(RuntimeError, "encrypted memory key unavailable"):
            service.erase(self.owner)

        self.assertEqual(service.status(self.owner), {"enabled": False})
        self.assertEqual(service.list(self.owner), [])
        self.assertEqual(service.insights(self.owner), [])
        self.assertEqual(
            service.context_for_owner(self.owner.user_id).context_entries(query="private"),
            [],
        )
        with self.assertRaisesRegex(PermissionError, "memory_consent_required"):
            service.remember(self.owner, "must not be opened or saved")

if __name__ == "__main__":
    unittest.main()
