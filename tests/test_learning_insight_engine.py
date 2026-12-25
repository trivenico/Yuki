"""Tests for deterministic privacy-safe learning insight analysis."""
import unittest

from learning.insight_engine import LearningInsightError, analyze_experience_summary


def summary(groups):
    outcomes = ("success", "partial", "failure", "user_corrected")
    normalized = {
        task_type: {name: values.get(name, 0) for name in outcomes}
        for task_type, values in groups.items()
    }
    by_outcome = {
        name: sum(values[name] for values in normalized.values())
        for name in outcomes
    }
    return {
        "total": sum(by_outcome.values()),
        "by_outcome": by_outcome,
        "by_task_type": normalized,
        "training_eligible_signals": 0,
        "contains_conversation_content": False,
    }


class LearningInsightTests(unittest.TestCase):
    def test_repeated_failures_produce_deterministic_recommendation(self):
        result = analyze_experience_summary(summary({
            "coding": {"success": 3, "partial": 9, "failure": 3, "user_corrected": 2},
            "research": {"success": 9, "partial": 0, "failure": 1, "user_corrected": 0},
        }), min_samples=5, failure_threshold=0.4)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].task_type, "coding")
        self.assertEqual(result[0].sample_count, 8)
        self.assertEqual(result[0].failure_count, 5)
        self.assertEqual(result[0].failure_rate, 0.625)
        self.assertIn("test coverage", result[0].recommendation)

    def test_partial_outcomes_do_not_inflate_failure_denominator(self):
        result = analyze_experience_summary(summary({
            "writing": {"success": 2, "partial": 100, "failure": 2, "user_corrected": 0},
        }), min_samples=4, failure_threshold=0.5)
        self.assertEqual(result[0].failure_rate, 0.5)
        self.assertEqual(result[0].sample_count, 4)

    def test_minimum_sample_gate_avoids_small_sample_overreaction(self):
        result = analyze_experience_summary(summary({
            "workflow": {"success": 0, "partial": 0, "failure": 2, "user_corrected": 0},
        }), min_samples=5)
        self.assertEqual(result, [])

    def test_no_raw_content_or_ambiguous_summary_is_accepted(self):
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary({"by_task_type": {}})
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary({
                "by_task_type": {}, "contains_conversation_content": True,
            })

    def test_malformed_counts_and_thresholds_fail_closed(self):
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(summary({
                "coding": {"success": True, "failure": 0},
            }))
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(summary({}), failure_threshold=2)


    def test_inconsistent_aggregate_totals_fail_closed(self):
        evidence = summary({"coding": {"success": 3, "failure": 2}})
        evidence["total"] += 1
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(evidence)

        evidence = summary({"coding": {"success": 3, "failure": 2}})
        evidence["by_outcome"]["failure"] = 1
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(evidence)

    def test_unknown_outcome_fields_are_rejected(self):
        evidence = summary({"coding": {"success": 3, "failure": 2}})
        evidence["by_task_type"]["coding"]["unexpected"] = 4
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(evidence)

    def test_non_finite_failure_thresholds_are_rejected(self):
        for threshold in (float("nan"), float("inf"), float("-inf"), 10 ** 1000):
            with self.subTest(threshold=threshold), self.assertRaises(LearningInsightError):
                analyze_experience_summary(summary({}), failure_threshold=threshold)

    def test_aggregate_counts_are_bounded_by_experience_store_capacity(self):
        evidence = summary({"coding": {"success": 10_001}})
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(evidence)

        evidence = summary({})
        evidence["total"] = 10_001
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(evidence)


    def test_global_outcome_aggregates_are_bounded_by_ledger_capacity(self):
        evidence = summary({"coding": {"success": 1}})
        evidence["by_outcome"]["success"] = 10_001
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(evidence)

        evidence = summary({})
        evidence["by_outcome"]["failure"] = 10 ** 1000
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(evidence)

    def test_output_is_sorted_by_failure_rate_then_task_type(self):
        result = analyze_experience_summary(summary({
            "writing": {"success": 1, "failure": 4},
            "coding": {"success": 1, "failure": 4},
            "research": {"success": 1, "failure": 3},
        }), min_samples=1, failure_threshold=0)
        self.assertEqual(
            [item.task_type for item in result],
            ["coding", "writing", "research"],
        )


if __name__ == "__main__":
    unittest.main()
