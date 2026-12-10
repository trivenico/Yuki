import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from companion.owner_memory_factory import OwnerMemoryFactory
from companion.memory_consent import MemoryConsentError


class FakeEmbedder:
    def __init__(self):
        self.calls = []

    def generate_embeddings(self, *, inputs):
        self.calls.append(list(inputs))
        return [[1.0, 0.0] for _ in inputs]


class OwnerMemoryFactoryTests(unittest.TestCase):
    def test_memory_is_disabled_by_default_and_factory_returns_none(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryFactory({"memory_directory": directory})
            self.assertIsNone(factory("owner-a"))
            self.assertEqual(list(Path(directory).glob("*")), [])
            factory.close()

    def test_each_owner_gets_distinct_store_and_consent_stays_off(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryFactory({
                "memory_enabled": True,
                "memory_directory": directory,
            })
            first = factory("owner-a")
            second = factory("owner-b")
            self.assertIsNot(first, second)
            self.assertEqual(first.owner_id, "owner-a")
            self.assertEqual(second.owner_id, "owner-b")
            with self.assertRaises(MemoryConsentError):
                first.remember("private owner A note")
            first.enable()
            first.remember("private owner A note")
            self.assertEqual(second.list_memories(), [])
            paths = list(Path(directory).glob("*.json"))
            self.assertEqual(len(paths), 2)
            self.assertNotEqual(paths[0].name, paths[1].name)
            factory.close()
            self.assertFalse(first.context_enabled)

    def test_concurrent_first_access_returns_one_owner_memory_instance(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryFactory({
                "memory_enabled": True,
                "memory_directory": directory,
            })
            with ThreadPoolExecutor(max_workers=12) as pool:
                memories = list(pool.map(factory, ["same-owner"] * 48))
            self.assertTrue(all(memory is memories[0] for memory in memories))
            self.assertEqual(len(list(Path(directory).glob("*.json"))), 1)
            factory.close()

    def test_separate_factory_instances_serialize_concurrent_writes_for_same_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {
                "memory_enabled": True,
                "memory_directory": directory,
            }
            first_factory = OwnerMemoryFactory(config)
            second_factory = OwnerMemoryFactory(config)
            first = first_factory("owner-a")
            second = second_factory("owner-a")
            first.enable()
            second.enable()

            def write(index):
                target = first if index % 2 == 0 else second
                target.remember(f"concurrent owner note {index}")

            with ThreadPoolExecutor(max_workers=12) as pool:
                list(pool.map(write, range(48)))

            entries = first.list_memories(limit=100)
            self.assertEqual(len(entries), 48)
            self.assertEqual(
                {entry["text"] for entry in entries},
                {f"concurrent owner note {index}" for index in range(48)},
            )
            first_factory.close()
            second_factory.close()

    def test_semantic_retrieval_is_injected_but_still_requires_context_consent(self):
        with tempfile.TemporaryDirectory() as directory:
            embedder = FakeEmbedder()
            factory = OwnerMemoryFactory({
                "memory_enabled": True,
                "memory_semantic_retrieval": True,
                "memory_directory": directory,
            }, embedding_provider=embedder)
            memory = factory("owner-a")
            memory.enable()
            memory.remember("The user prefers concise answers.", category="preference")
            self.assertEqual(memory.context_entries(query="brief response"), [])
            self.assertEqual(embedder.calls, [])
            memory.enable_context()
            rows = memory.context_entries(query="brief response")
            self.assertEqual(rows[0]["text"], "The user prefers concise answers.")
            self.assertTrue(embedder.calls)
            factory.close()

    def test_bm25_retrieval_is_opt_in_and_still_requires_context_consent(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import patch
        from companion.bm25_memory_retriever import BM25MemoryRetriever

        calls = []

        class FakeBM25:
            def __init__(self, **kwargs):
                self.corpus = []

            def index(self, corpus, show_progress=True):
                self.corpus = corpus

            def retrieve(self, queries, *, k, show_progress=True):
                scores = [
                    sum(token in document for token in queries[0])
                    for document in self.corpus
                ]
                ranked = sorted(range(len(scores)), key=lambda i: (-scores[i], -i))[:k]
                calls.append(True)
                return SimpleNamespace(
                    documents=[[item for item in ranked]],
                    scores=[[scores[item] for item in ranked]],
                )

        with tempfile.TemporaryDirectory() as directory, patch.dict(
            sys.modules, {"bm25s": SimpleNamespace(BM25=FakeBM25)},
        ):
            factory = OwnerMemoryFactory({
                "memory_enabled": True,
                "memory_bm25_retrieval": True,
                "memory_directory": directory,
            })
            memory = factory("owner-a")
            self.assertIsInstance(memory._retriever, BM25MemoryRetriever)
            memory.enable()
            memory.remember("The deployment region is east.", category="note")
            memory.remember("The favorite music is jazz.", category="note")
            self.assertEqual(memory.context_entries(query="deployment region"), [])
            self.assertEqual(calls, [])
            memory.enable_context()
            rows = memory.context_entries(query="deployment region")
            self.assertEqual(rows[0]["text"], "The deployment region is east.")
            self.assertTrue(calls)
            factory.close()

    def test_bm25_and_semantic_retrieval_compose_as_hybrid(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import patch
        from companion.hybrid_memory_retrieval import HybridMemoryRetriever

        class FakeBM25:
            def __init__(self, **kwargs):
                self.corpus = []
            def index(self, corpus, show_progress=True):
                self.corpus = corpus
            def retrieve(self, queries, *, k, show_progress=True):
                scores = [sum(token in doc for token in queries[0]) for doc in self.corpus]
                ranked = sorted(range(len(scores)), key=lambda i: (-scores[i], -i))[:k]
                return SimpleNamespace(documents=[ranked], scores=[[scores[i] for i in ranked]])

        with tempfile.TemporaryDirectory() as directory, patch.dict(
            sys.modules, {"bm25s": SimpleNamespace(BM25=FakeBM25)},
        ):
            factory = OwnerMemoryFactory({
                "memory_enabled": True,
                "memory_semantic_retrieval": True,
                "memory_bm25_retrieval": True,
                "memory_directory": directory,
            }, embedding_provider=FakeEmbedder())
            memory = factory("owner-a")
            self.assertIsInstance(memory._retriever, HybridMemoryRetriever)
            self.assertTrue(callable(memory._retriever._lexical_search))
            memory.enable()
            memory.remember("The deployment region is east.")
            memory.remember("The favorite music is jazz.")
            memory.enable_context()
            rows = memory.context_entries(query="deployment region")
            self.assertEqual(rows[0]["text"], "The deployment region is east.")
            factory.close()

    def test_semantic_mode_rejects_missing_embedding_provider(self):
        with self.assertRaisesRegex(ValueError, "local embedding provider"):
            OwnerMemoryFactory({
                "memory_enabled": True,
                "memory_semantic_retrieval": True,
            })

    def test_owner_identifiers_are_validated_and_storage_names_are_opaque(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryFactory({
                "memory_enabled": True,
                "memory_directory": directory,
            })
            for invalid_owner in (" ", " owner-a", "owner-a ", "owner\\t-a", "bad\\nowner", "x" * 129, None):
                with self.subTest(owner=invalid_owner):
                    with self.assertRaises(ValueError):
                        factory(invalid_owner)
            bound = factory("sensitive-owner-id")
            self.assertEqual(bound.owner_id, "sensitive-owner-id")
            names = [path.name for path in Path(directory).glob("*.json")]
            self.assertEqual(len(names), 1)
            self.assertNotIn("sensitive-owner-id", names[0])
            factory.close()

    def test_closed_factory_rejects_new_memory_sessions(self):
        factory = OwnerMemoryFactory({"memory_enabled": True})
        factory.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            factory("owner-a")


if __name__ == "__main__":
    unittest.main()
