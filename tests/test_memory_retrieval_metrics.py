import unittest

from evaluation.memory_retrieval_metrics import retrieval_metrics


class MemoryRetrievalMetricsTests(unittest.TestCase):
    def test_metrics_report_rank_quality(self):
        result = retrieval_metrics(["a", "b", "c"], {"b", "c"}, k=3)
        self.assertAlmostEqual(result["precision_at_k"], 2 / 3)
        self.assertEqual(result["recall_at_k"], 1.0)
        self.assertEqual(result["reciprocal_rank"], 0.5)
        self.assertGreater(result["ndcg_at_k"], 0.0)
        self.assertLessEqual(result["ndcg_at_k"], 1.0)

    def test_empty_relevance_has_zero_recall_and_ndcg(self):
        result = retrieval_metrics(["a"], set(), k=5)
        self.assertEqual(result["recall_at_k"], 0.0)
        self.assertEqual(result["ndcg_at_k"], 0.0)

    def test_rejects_duplicate_ranked_ids_and_bad_k(self):
        with self.assertRaisesRegex(ValueError, "duplicates"):
            retrieval_metrics(["a", "a"], {"a"})
        with self.assertRaisesRegex(ValueError, "between 1 and 100"):
            retrieval_metrics(["a"], {"a"}, k=0)

    def test_rejects_unbounded_candidate_collections(self):
        with self.assertRaisesRegex(ValueError, "candidate bound"):
            retrieval_metrics(["a"] * 10_001, {"a"})
        with self.assertRaisesRegex(ValueError, "bounded set"):
            retrieval_metrics(["a"], {str(index) for index in range(10_001)})


if __name__ == "__main__":
    unittest.main()
