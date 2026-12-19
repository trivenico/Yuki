import tempfile
import unittest
from pathlib import Path

from core.owner_memory_service import OwnerMemoryService


class Consent:
    def __init__(self, enabled=False):
        self.enabled = enabled

    def is_enabled(self, owner_id):
        return self.enabled

    def set_enabled(self, owner_id, enabled):
        self.enabled = enabled


class FakeKeyringBackend:
    priority = 1


class FakeKeyring:
    def __init__(self):
        self.values = {}
        self.backend = FakeKeyringBackend()

    def get_keyring(self):
        return self.backend

    def get_password(self, service, account):
        return self.values.get((service, account))

    def set_password(self, service, account, value):
        self.values[(service, account)] = value


class LocalEmbedder:
    local_only = True
    network_access = False

    def embed(self, text):
        return {
            "Python": [1.0, 0.0],
            "Python preferred setup": [1.0, 0.0],
            "Python obsolete setup": [-1.0, 0.0],
            "coding setup": [1.0, 0.0],
            "Python application design": [1.0, 0.0],
            "unrelated gardening": [-1.0, 0.0],
        }[text]


class OwnerMemorySemanticRetrievalTests(unittest.TestCase):
    def test_opt_in_semantic_reranking_only_reorders_lexical_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = Consent(enabled=True)
            service = OwnerMemoryService(
                Path(directory) / "memory", consent,
                keyring_module=FakeKeyring(),
                semantic_embedder_for_owner=lambda owner: LocalEmbedder(),
            )
            store = service.store_for_owner("alice")
            store.add("Python preferred setup", category="preference")
            store.add("Python obsolete setup", category="note")

            ranked = service.context_for_owner("alice").context_entries(
                query="Python", limit=10,
            )
            self.assertEqual([item["text"] for item in ranked], ["Python preferred setup"])

    def test_store_facade_semantic_search_recalls_without_lexical_overlap(self):
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "memory", Consent(enabled=True),
                keyring_module=FakeKeyring(),
                semantic_embedder_for_owner=lambda owner: LocalEmbedder(),
            )
            store = service.store_for_owner("alice")
            store.add("Python application design")
            store.add("unrelated gardening")
            ranked = store.context_entries(query="coding setup", limit=10)
            self.assertEqual([item["text"] for item in ranked], ["Python application design"])

    def test_semantic_search_recalls_candidates_without_lexical_overlap(self):
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "memory", Consent(enabled=True),
                keyring_module=FakeKeyring(),
                semantic_embedder_for_owner=lambda owner: LocalEmbedder(),
            )
            store = service.store_for_owner("alice")
            store.add("Python application design")
            store.add("unrelated gardening")
            ranked = service.context_for_owner("alice").context_entries(
                query="coding setup", limit=10,
            )
            self.assertEqual([item["text"] for item in ranked], ["Python application design"])

    def test_semantic_provider_is_not_resolved_without_consent(self):
        with tempfile.TemporaryDirectory() as directory:
            calls = []
            service = OwnerMemoryService(
                Path(directory) / "memory", Consent(enabled=False),
                keyring_module=FakeKeyring(),
                semantic_embedder_for_owner=lambda owner: calls.append(owner),
            )
            service.store_for_owner("alice").add("Python preferred setup")
            self.assertEqual(
                service.context_for_owner("alice").context_entries(query="Python", limit=10),
                [],
            )
            self.assertEqual(calls, [])

    def test_semantic_provider_failure_preserves_lexical_results(self):
        with tempfile.TemporaryDirectory() as directory:
            def broken_provider(owner):
                raise RuntimeError("local model unavailable")
            service = OwnerMemoryService(
                Path(directory) / "memory", Consent(enabled=True),
                keyring_module=FakeKeyring(),
                semantic_embedder_for_owner=broken_provider,
            )
            store = service.store_for_owner("alice")
            store.add("Python preferred setup")
            ranked = service.context_for_owner("alice").context_entries(
                query="Python", limit=10,
            )
            self.assertEqual([item["text"] for item in ranked], ["Python preferred setup"])

    def test_embedding_failure_preserves_lexical_context(self):
        class BrokenEmbedder:
            local_only = True
            network_access = False
            def embed(self, text):
                raise RuntimeError("embedding backend unavailable")

        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "memory", Consent(enabled=True),
                keyring_module=FakeKeyring(),
                semantic_embedder_for_owner=lambda owner: BrokenEmbedder(),
            )
            service.store_for_owner("alice").add("Python preferred setup")
            ranked = service.context_for_owner("alice").context_entries(
                query="Python", limit=10,
            )
            self.assertEqual([item["text"] for item in ranked], ["Python preferred setup"])

    def test_semantic_candidate_snapshot_is_bounded_to_recent_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "memory", Consent(enabled=True),
                keyring_module=FakeKeyring(),
            )
            store = service.store_for_owner("alice")
            store.add("older memory")
            store.add("middle memory")
            store.add("newest memory")
            candidates = store.semantic_candidates(limit=2)
            self.assertEqual(
                [item["text"] for item in candidates],
                ["middle memory", "newest memory"],
            )

    def test_semantic_candidates_remain_owner_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "memory", Consent(enabled=True),
                keyring_module=FakeKeyring(),
            )
            service.store_for_owner("alice").add("Alice private preference")
            service.store_for_owner("bob").add("Bob private preference")

            alice = service.store_for_owner("alice").semantic_candidates()
            bob = service.store_for_owner("bob").semantic_candidates()
            self.assertEqual([item["text"] for item in alice], ["Alice private preference"])
            self.assertEqual([item["text"] for item in bob], ["Bob private preference"])

    def test_semantic_candidate_limit_rejects_bool_and_out_of_range(self):
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "memory", Consent(enabled=True),
                keyring_module=FakeKeyring(),
            )
            store = service.store_for_owner("alice")
            for invalid in (True, False, 0, -1, store.MAX_ENTRIES + 1):
                with self.subTest(limit=invalid):
                    with self.assertRaises(ValueError):
                        store.semantic_candidates(limit=invalid)

    def test_semantic_snapshot_exposes_only_approved_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "memory", Consent(enabled=True),
                keyring_module=FakeKeyring(),
            )
            store = service.store_for_owner("alice")
            store._load = lambda: [{
                "id": "memory-1",
                "created_at": "2026-12-19T00:00:00+00:00",
                "category": "preference",
                "provenance": "owner_explicit",
                "text": "Use concise explanations",
                "internal_secret": "must-not-leak",
                "provider_token": "must-not-leak",
            }]

            snapshot = store.semantic_candidates(limit=1)
            self.assertEqual(len(snapshot), 1)
            self.assertEqual(
                set(snapshot[0]),
                {"id", "created_at", "category", "provenance", "text"},
            )
            self.assertNotIn("internal_secret", snapshot[0])
            self.assertNotIn("provider_token", snapshot[0])

    def test_semantic_provider_factory_must_be_callable(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "callable"):
                OwnerMemoryService(
                    Path(directory) / "memory", Consent(),
                    semantic_embedder_for_owner=object(),
                )


if __name__ == "__main__":
    unittest.main()
