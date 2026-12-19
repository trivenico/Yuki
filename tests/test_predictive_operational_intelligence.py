import unittest

from core.predictive_operational_intelligence import PredictiveOperationalIntelligence


class PredictiveOperationalIntelligenceTests(unittest.TestCase):
    def test_increasing_failures_raise_ranked_advisory_risks(self):
        risks = PredictiveOperationalIntelligence.analyze([
            {"check_name": "minor", "current_window_failures": 2, "previous_window_failures": 1},
            {"check_name": "moderate", "current_window_failures": 4, "previous_window_failures": 2},
            {"check_name": "critical", "current_window_failures": 8, "previous_window_failures": 3},
            {"check_name": "stable", "current_window_failures": 4, "previous_window_failures": 4},
        ])
        self.assertEqual([item.check_name for item in risks], ["critical", "moderate", "minor"])
        self.assertEqual([item.risk for item in risks], ["high", "medium", "low"])

    def test_small_or_non_increasing_samples_do_not_raise_alert(self):
        risks = PredictiveOperationalIntelligence.analyze([
            {"check_name": "one", "current_window_failures": 1, "previous_window_failures": 0},
            {"check_name": "declining", "current_window_failures": 2, "previous_window_failures": 5},
            {"check_name": "same", "current_window_failures": 3, "previous_window_failures": 3},
        ])
        self.assertEqual(risks, ())

    def test_invalid_records_are_ignored_and_input_is_bounded(self):
        rows = [None, {"check_name": "bad", "current_window_failures": True, "previous_window_failures": 0}]
        rows.extend({"check_name": "warning", "current_window_failures": 5, "previous_window_failures": 1} for _ in range(205))
        risks = PredictiveOperationalIntelligence.analyze(rows)
        # The input cap applies before validation: two invalid rows occupy
        # slots in the first 200 and the remaining five valid rows are ignored.
        self.assertEqual(len(risks), 198)

    def test_rejects_unbounded_input_shape(self):
        with self.assertRaises(TypeError):
            PredictiveOperationalIntelligence.analyze({"check_name": "bad"})


if __name__ == "__main__":
    unittest.main()
