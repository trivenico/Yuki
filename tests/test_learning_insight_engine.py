"""Tests for deterministic privacy-safe learning insight analysis."""
import unittest

from learning.insight_engine import LearningInsightError, analyze_experience_summary


def summary(groups):
    return {
        "total": sum(sum(values.values()) for values in groups.values()),
        "by_outcome": {},
        "by_task_type": groups,
        "training_eligible_signals": 0,
        "contains_conversation_content": False,
    }


class LearningInsightTests(unittest.TestCase):
    def test_repeated_failures_produce_deterministic_recommendation(self):
        data = summary({
            "coding": {"success": 3, "partial": 9, "failure": 3, "user_corrected": 2},
            "research": {"success": 9, "partial": 0, "failure": 1, "user_corrected": 0},
        })
        result = analyze_experience_summary(data, min_samples=5, failure_threshold=0.4)
        self.assertEqual([item.task_type for item in result], ["coding"])
        self.assertEqual(result[0].sample_count, 8)
        self.assertEqual(result[0].failure_count, 5)
        self.assertEqual(result[0].failure_rate, 0.625)
        self.assertEqual(result, analyze_experience_summary(data, min_samples=5, failure_threshold=0.4))

    def test_partial_outcomes_do_not_inflate_failure_denominator(self):
        data = summary({"writing": {
            "success": 3, "partial": 100, "failure": 2, "user_corrected": 0,
        }})
        self.assertEqual(len(analyze_experience_summary(data, min_samples=5)), 0)

    def test_minimum_sample_threshold_prevents_small_sample_claims(self):
        data = summary({"planning": {
            "success": 1, "partial": 0, "failure": 4, "user_corrected": 0,
        }})
        self.assertEqual(len(analyze_experience_summary(data, min_samples=6)), 0)

    def test_content_bearing_or_untyped_summaries_are_rejected(self):
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary({"by_task_type": {}})
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary({
                "contains_conversation_content": True, "by_task_type": {},
            })

    def test_malformed_counts_and_non_finite_thresholds_are_rejected(self):
        data = summary({"coding": {
            "success": 1, "partial": 0, "failure": True, "user_corrected": 0,
        }})
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(data)
        valid = summary({"coding": {
            "success": 1, "partial": 0, "failure": 4, "user_corrected": 0,
        }})
        with self.assertRaises(LearningInsightError):
            analyze_experience_summary(valid, failure_threshold=float("nan"))


if __name__ == "__main__":
    unittest.main()
