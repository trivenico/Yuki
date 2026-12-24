import unittest

from companion.memory_intelligence import analyze_memories


class MemoryIntelligenceTests(unittest.TestCase):
    def test_exact_duplicates_return_ids_but_never_memory_text(self):
        entries = [
            {"id": "a" * 32, "text": "Yuki remembers approved deployment policy."},
            {"id": "b" * 32, "text": "  YUKI remembers approved deployment policy. "},
        ]
        findings = analyze_memories(entries)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["kind"], "exact_duplicate")
        self.assertEqual(findings[0]["left_memory_id"], "a" * 32)
        self.assertEqual(findings[0]["right_memory_id"], "b" * 32)
        self.assertNotIn("text", findings[0])
        self.assertTrue(findings[0]["requires_human_review"])

    def test_opposing_terms_are_only_advisory(self):
        findings = analyze_memories([
            {"id": "a", "text": "The feature flag is enabled for production."},
            {"id": "b", "text": "The feature flag is disabled for production."},
        ])
        self.assertEqual(findings[0]["kind"], "possible_contradiction")
        self.assertTrue(findings[0]["requires_human_review"])

    def test_candidate_input_is_bounded_even_for_generators(self):
        entries = ({"id": str(i), "text": f"memory {i}"} for i in range(10**9))
        with self.assertRaisesRegex(ValueError, "memory_insight_candidate_limit_exceeded"):
            analyze_memories(entries)

    def test_invalid_limits_are_rejected(self):
        for limit in (0, -1, 101, True):
            with self.assertRaisesRegex(ValueError, "memory_insight_limit_invalid"):
                analyze_memories([], limit=limit)


if __name__ == "__main__":
    unittest.main()
