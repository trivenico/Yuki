import unittest
from datetime import datetime, timezone

from core.temporal_context import classify_temporal_status


class TemporalContextTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)

    def test_explicit_historical_language_is_advisory(self):
        result = classify_temporal_status("I used to work in Berlin", now=self.now)
        self.assertEqual(result["status"], "historical")
        self.assertEqual(result["reason"], "explicit_historical_language")

    def test_future_intention_is_not_mislabelled_as_current_fact(self):
        result = classify_temporal_status("I plan to move to Berlin", now=self.now)
        self.assertEqual(result["status"], "future_intent")

    def test_ambiguous_past_tense_is_not_overclassified(self):
        result = classify_temporal_status("I worked in Berlin", now=self.now)
        self.assertEqual(result["status"], "current_or_unspecified")

    def test_expired_retention_takes_precedence(self):
        result = classify_temporal_status(
            "I used to work in Berlin",
            expires_at="2026-12-09T11:59:00+00:00", now=self.now,
        )
        self.assertEqual(result["status"], "expired")
        self.assertEqual(result["reason"], "retention_expired")

    def test_future_expiry_does_not_mark_memory_expired(self):
        result = classify_temporal_status(
            "I prefer tea", expires_at="2026-12-10T00:00:00+00:00", now=self.now,
        )
        self.assertEqual(result["status"], "current_or_unspecified")

    def test_naive_expiry_is_rejected(self):
        with self.assertRaises(ValueError):
            classify_temporal_status("A fact", expires_at="2026-12-10T00:00:00", now=self.now)

    def test_naive_clock_is_rejected(self):
        with self.assertRaises(ValueError):
            classify_temporal_status("A fact", now=datetime(2026, 12, 9))

    def test_utc_normalization_overflow_is_rejected_for_clock_and_expiry(self):
        with self.assertRaisesRegex(ValueError, "reference time"):
            classify_temporal_status(
                "A fact", now=datetime.fromisoformat("0001-01-01T00:00:00+23:59"),
            )
        with self.assertRaisesRegex(ValueError, "expires_at"):
            classify_temporal_status(
                "A fact", expires_at="0001-01-01T00:00:00+23:59", now=self.now,
            )


if __name__ == "__main__":
    unittest.main()
