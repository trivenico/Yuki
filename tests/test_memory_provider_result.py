import unittest

from core.memory_context import build_memory_context_provider_result, build_memory_context_system_text


class MemoryProviderResultTests(unittest.TestCase):
    class Memory:
        context_enabled = True

        def __init__(self, entries):
            self.entries = entries

        def context_entries(self, *, query, limit):
            return self.entries[:limit]

    def test_only_explicit_claim_metadata_becomes_structured_evidence(self):
        memory = self.Memory([
            {"id": "m1", "category": "note", "text": "The deployment region is east.",
             "claim_key": "deployment.region", "claim_value": "east"},
            {"id": "m2", "category": "note", "text": "The service uses Python."},
        ])
        result = build_memory_context_provider_result(memory, "deployment region", max_chars=2400)
        self.assertEqual(result.source, "owner_memory")
        self.assertEqual(len(result.claims), 1)
        self.assertEqual(result.claims[0]["claim_key"], "deployment.region")
        self.assertEqual(result.claims[0]["claim_value"], "east")
        self.assertEqual(result.metadata["structured_claim_count"], 1)
        self.assertIn("The deployment region is east.", result.rendered_text)

    def test_unstructured_memory_never_infers_claims_from_prose(self):
        memory = self.Memory([
            {"id": "m1", "category": "note", "text": "The deployment region is east."},
        ])
        result = build_memory_context_provider_result(memory, "deployment region", max_chars=1800)
        self.assertEqual(result.claims, ())

    def test_legacy_string_api_remains_compatible(self):
        memory = self.Memory([
            {"id": "m1", "category": "note", "text": "A saved note",
             "claim_key": "deployment.region", "claim_value": "east"},
        ])
        result = build_memory_context_provider_result(memory, "saved note", max_chars=1800)
        legacy = build_memory_context_system_text(memory, "saved note", max_chars=1800)
        self.assertEqual(legacy, result.rendered_text)


if __name__ == "__main__":
    unittest.main()
