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

    def test_cli_exposes_unscored_benchmark_catalog(self):
        from yuki_cli import run_cli

        output = []
        code = run_cli(["intelligence", "benchmarks"], output_fn=output.append)
        self.assertEqual(code, 0)
        self.assertEqual(len(output), 1)
        self.assertIn('"status": "measurement_plan_only"', output[0])
        self.assertIn('"agi_claim": false', output[0])
        self.assertIn('"asi_claim": false', output[0])

    def test_scores_cannot_grant_automatic_promotion_or_autonomy(self):
        policy = build_capability_benchmark_catalog()["promotion_policy"]
        self.assertFalse(policy["automatic_model_promotion"])
        self.assertFalse(policy["autonomy_expansion_from_scores"])
        self.assertTrue(policy["requires_independent_review"])
        self.assertTrue(policy["requires_human_approval_for_high_impact"])


if __name__ == "__main__":
    unittest.main()
