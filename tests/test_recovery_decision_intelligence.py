import unittest

from core.recovery_decision_intelligence import RecoveryDecisionIntelligence


class RecoveryDecisionIntelligenceTests(unittest.TestCase):
    def test_only_verified_outcomes_affect_effectiveness(self):
        events = [
            {"action": "restart_provider", "status": "verified"},
            {"action": "restart_provider", "status": "verification_failed"},
            {"action": "restart_provider", "status": "completed"},
            {"action": "restart_provider", "status": "started"},
        ]
        insight, = RecoveryDecisionIntelligence.analyze(events)
        self.assertEqual(insight.verified_successes, 1)
        self.assertEqual(insight.verification_failures, 1)
        self.assertEqual(insight.unverified_completions, 1)
        self.assertEqual(insight.verified_trials, 2)
        self.assertEqual(insight.success_rate, 0.5)
        self.assertEqual(insight.confidence, "low")

    def test_ranking_uses_smoothed_verified_success_rate(self):
        events = (
            [{"action": "action_a", "status": "verified"}] * 8
            + [{"action": "action_b", "status": "verification_failed"}] * 8
        )
        results = RecoveryDecisionIntelligence.analyze(events)
        self.assertEqual(results[0].action, "action_a")
        self.assertEqual(results[0].confidence, "medium")
        self.assertGreater(results[0].rank_score, results[1].rank_score)

    def test_unverified_only_action_is_not_claimed_effective(self):
        results = RecoveryDecisionIntelligence.analyze([
            {"action": "legacy_action", "status": "completed"}
        ])
        self.assertEqual(results[0].verified_trials, 0)
        self.assertEqual(results[0].success_rate, 0.0)
        self.assertEqual(results[0].confidence, "low")
        self.assertEqual(results[0].unverified_completions, 1)

    def test_invalid_events_are_ignored_and_input_is_bounded(self):
        events = [None, {"action": "", "status": "verified"}]
        events.extend({"action": "valid", "status": "verified"} for _ in range(205))
        results = RecoveryDecisionIntelligence.analyze(events)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].verified_trials, 199)

    def test_rejects_mapping_as_event_collection(self):
        with self.assertRaises(TypeError):
            RecoveryDecisionIntelligence.analyze({"action": "wrong"})


if __name__ == "__main__":
    unittest.main()
