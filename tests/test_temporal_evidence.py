import unittest
from core.temporal_evidence import build_temporal_evidence

class TemporalEvidenceTests(unittest.TestCase):
    def test_unknown_time_is_explicit(self):
        value = build_temporal_evidence("legacy")
        self.assertEqual(value["age_basis"], "unknown")
        self.assertIsNone(value["source_event_at"])
        self.assertEqual(value["freshness"], "not_inferred")
    def test_event_time_is_distinct_from_record_lifecycle(self):
        value = build_temporal_evidence("task", event_at="2026-12-09T12:00:00+04:00", created_at="2026-12-09T07:00:00Z", updated_at="2026-12-09T08:00:00Z")
        self.assertEqual(value["source_event_at"], "2026-12-09T08:00:00+00:00")
        self.assertEqual(value["age_basis"], "source_event_time")
    def test_monotonic_age_is_not_wall_clock(self):
        value = build_temporal_evidence("working", elapsed_age_seconds=91)
        self.assertEqual(value["age_basis"], "process_monotonic_elapsed")
        self.assertIsNone(value["as_of"])
    def test_naive_and_reversed_timestamps_rejected(self):
        with self.assertRaises(ValueError): build_temporal_evidence("memory", created_at="2026-12-09T08:00:00")
        with self.assertRaises(ValueError): build_temporal_evidence("memory", created_at="2026-12-09T09:00:00Z", updated_at="2026-12-09T08:00:00Z")

if __name__ == "__main__": unittest.main()
