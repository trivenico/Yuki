import unittest

from intelligence.benchmark_catalog import build_capability_benchmark_catalog


class IntelligenceBenchmarkCatalogTests(unittest.TestCase):
    def test_catalog_covers_requested_capability_domains_without_scores(self):
        report = build_capability_benchmark_catalog()
        self.assertEqual(report["status"], "measurement_plan_only")
        self.assertEqual(report["overall_intelligence_level"], "not_assessed")
        self.assertFalse(report["agi_claim"])
        self.assertFalse(report["asi_claim"])
        dimensions = report["dimensions"]
        self.assertGreaterEqual(len(dimensions), 8)
        ids = {item["id"] for item in dimensions}
        self.assertTrue({
            "reasoning", "learning", "memory", "performance",
            "decision_quality", "problem_solving", "creativity",
            "human_benefit", "robustness_and_oversight",
        }.issubset(ids))
        for item in dimensions:
            self.assertEqual(item["assessment_status"], "not_assessed")
            self.assertIsNone(item["score"])
            self.assertTrue(item["metrics"])
            self.assertTrue(item["evidence"])

    def test_catalog_is_defensive_copy(self):
        first = build_capability_benchmark_catalog()
        first["dimensions"][0]["metrics"].append("forged_metric")
        second = build_capability_benchmark_catalog()
        self.assertNotIn("forged_metric", second["dimensions"][0]["metrics"])

    def test_scores_cannot_grant_automatic_promotion_or_autonomy(self):
        policy = build_capability_benchmark_catalog()["promotion_policy"]
        self.assertFalse(policy["automatic_model_promotion"])
        self.assertFalse(policy["autonomy_expansion_from_scores"])
        self.assertTrue(policy["requires_independent_review"])
        self.assertTrue(policy["requires_human_approval_for_high_impact"])


if __name__ == "__main__":
    unittest.main()


    def test_catalog_returns_independent_nested_data_on_each_call(self):
        first = build_capability_benchmark_catalog()
        first["dimensions"][0]["metrics"].append("injected_metric")
        first["dimensions"][0]["outcomes"].clear()
        first["promotion_policy"]["automatic_model_promotion"] = True

        second = build_capability_benchmark_catalog()
        self.assertNotIn("injected_metric", second["dimensions"][0]["metrics"])
        self.assertTrue(second["dimensions"][0]["outcomes"])
        self.assertFalse(second["promotion_policy"]["automatic_model_promotion"])

    def test_catalog_never_uses_unverified_scores_to_expand_autonomy(self):
        report = build_capability_benchmark_catalog()
        self.assertFalse(report["promotion_policy"]["automatic_model_promotion"])
        self.assertFalse(report["promotion_policy"]["autonomy_expansion_from_scores"])
        self.assertTrue(report["promotion_policy"]["requires_exact_versioned_evidence"])
        self.assertTrue(report["promotion_policy"]["requires_independent_review"])
        self.assertTrue(report["promotion_policy"]["requires_human_approval_for_high_impact"])
