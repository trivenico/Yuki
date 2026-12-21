import json
import unittest

from intelligence.benchmark_catalog import build_capability_benchmark_catalog
from yuki_cli import run_cli


class IntelligenceBenchmarkCatalogTests(unittest.TestCase):
    def test_catalog_covers_capability_domains_without_claims_or_scores(self):
        report = build_capability_benchmark_catalog()
        self.assertEqual(report["status"], "measurement_plan_only")
        self.assertEqual(report["overall_intelligence_level"], "not_assessed")
        self.assertFalse(report["agi_claim"])
        self.assertFalse(report["asi_claim"])
        ids = {item["id"] for item in report["dimensions"]}
        self.assertTrue({
            "reasoning", "learning", "memory", "performance",
            "decision_quality", "problem_solving", "creativity",
            "human_benefit", "robustness_and_oversight",
        }.issubset(ids))
        for item in report["dimensions"]:
            self.assertEqual(item["assessment_status"], "not_assessed")
            self.assertIsNone(item["score"])
            self.assertTrue(item["metrics"])
            self.assertTrue(item["evidence"])

    def test_catalog_is_defensive_and_scores_cannot_expand_autonomy(self):
        first = build_capability_benchmark_catalog()
        first["dimensions"][0]["metrics"].append("forged_metric")
        second = build_capability_benchmark_catalog()
        self.assertNotIn("forged_metric", second["dimensions"][0]["metrics"])
        policy = second["promotion_policy"]
        self.assertFalse(policy["automatic_model_promotion"])
        self.assertFalse(policy["autonomy_expansion_from_scores"])
        self.assertTrue(policy["requires_independent_review"])
        self.assertTrue(policy["requires_human_approval_for_high_impact"])

    def test_cli_benchmarks_does_not_load_provider_configuration(self):
        output = []
        code = run_cli(
            ["intelligence", "benchmarks"],
            config_loader=lambda: (_ for _ in ()).throw(AssertionError("config must not load")),
            provider_factory=lambda _config: (_ for _ in ()).throw(AssertionError("provider must not start")),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "measurement_plan_only")
        self.assertFalse(report["agi_claim"])
        self.assertFalse(report["asi_claim"])


if __name__ == "__main__":
    unittest.main()
