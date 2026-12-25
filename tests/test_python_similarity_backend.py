"""Tests for the deterministic Python compute backend."""
import math
import unittest

from core.compute import PythonSimilarityBackend


class PythonSimilarityBackendTests(unittest.TestCase):
    def setUp(self):
        self.backend = PythonSimilarityBackend()

    def test_cosine_order_and_deterministic_ties(self):
        result = self.backend.top_k_cosine(
            [1.0, 0.0],
            [[0.0, 1.0], [1.0, 0.0], [2.0, 0.0], [-1.0, 0.0]],
            k=4,
        )
        self.assertEqual([item.index for item in result], [1, 2, 0, 3])
        self.assertAlmostEqual(result[0].score, 1.0)
        self.assertAlmostEqual(result[1].score, 1.0)
        self.assertAlmostEqual(result[2].score, 0.0)
        self.assertAlmostEqual(result[3].score, -1.0)

    def test_zero_vector_scores_zero(self):
        result = self.backend.top_k_cosine(
            [0.0, 0.0], [[1.0, 0.0], [0.0, 0.0]], k=2
        )
        self.assertEqual([item.score for item in result], [0.0, 0.0])

    def test_extreme_finite_values_remain_finite(self):
        result = self.backend.top_k_cosine(
            [1e308, 1e308],
            [[1e308, 1e308], [1e308, -1e308]],
            k=2,
        )
        self.assertTrue(math.isfinite(result[0].score))
        self.assertAlmostEqual(result[0].score, 1.0)
        self.assertAlmostEqual(result[1].score, 0.0)

    def test_empty_candidates(self):
        self.assertEqual(self.backend.top_k_cosine([1.0], [], k=5), [])

    def test_rejects_dimension_mismatch(self):
        with self.assertRaisesRegex(ValueError, "dimension_mismatch"):
            self.backend.top_k_cosine([1.0, 0.0], [[1.0]], k=1)

    def test_rejects_non_finite_values(self):
        for value in (math.nan, math.inf, -math.inf):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "finite"):
                    self.backend.top_k_cosine([1.0], [[value]], k=1)

    def test_rejects_bool_and_non_numeric_values(self):
        for vector in ([True], ["1"]):
            with self.subTest(vector=vector):
                with self.assertRaises(ValueError):
                    self.backend.top_k_cosine([1.0], [vector], k=1)

    def test_rejects_integer_overflow_during_float_conversion(self):
        with self.assertRaisesRegex(ValueError, "finite"):
            self.backend.top_k_cosine([10**10000], [[1]], k=1)

    def test_rejects_invalid_k(self):
        for value in (0, -1, True, 10_001, 1.5):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "top_k"):
                    self.backend.top_k_cosine([1.0], [[1.0]], k=value)

    def test_rejects_excessive_total_vector_work(self):
        query = [0.0] * 1000
        candidates = [[0.0] * 1000 for _ in range(501)]
        with self.assertRaisesRegex(ValueError, "total_vector_values"):
            self.backend.top_k_cosine(query, candidates, k=1)

    def test_clamps_k_to_candidate_count(self):
        result = self.backend.top_k_cosine([1.0], [[1.0]], k=10)
        self.assertEqual(len(result), 1)


if __name__ == "__main__":
    unittest.main()
