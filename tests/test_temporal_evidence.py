import unittest
from core.temporal_evidence import build_temporal_evidence, validate_temporal_evidence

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


    def test_contract_validator_accepts_builder_output_and_returns_copy(self):
        evidence = build_temporal_evidence(
            "task_result",
            event_at="2026-12-09T12:00:00+04:00",
            created_at="2026-12-09T07:00:00Z",
            updated_at="2026-12-09T08:00:00Z",
        )
        validated = validate_temporal_evidence(evidence)
        self.assertEqual(validated, evidence)
        self.assertIsNot(validated, evidence)

    def test_contract_validator_rejects_inconsistent_age_basis(self):
        evidence = build_temporal_evidence("task_result", created_at="2026-12-09T07:00:00Z")
        evidence["age_basis"] = "unknown"
        with self.assertRaises(ValueError):
            validate_temporal_evidence(evidence)

    def test_contract_validator_rejects_age_seconds_with_wall_clock_basis(self):
        evidence = build_temporal_evidence("task_result", created_at="2026-12-09T07:00:00Z")
        evidence["age_seconds"] = 12
        with self.assertRaises(ValueError):
            validate_temporal_evidence(evidence)

    def test_contract_validator_rejects_noncanonical_utc_timestamp(self):
        evidence = build_temporal_evidence("task_result", event_at="2026-12-09T12:00:00+04:00")
        evidence["source_event_at"] = "2026-12-09T12:00:00+04:00"
        with self.assertRaises(ValueError):
            validate_temporal_evidence(evidence)

    def test_builder_rejects_noncanonical_source(self):
        with self.assertRaises(ValueError):
            build_temporal_evidence("Task-Result")

    def test_builder_rejects_unsupported_and_oversized_timestamp_inputs(self):
        for invalid in (123, True, object()):
            with self.assertRaises(ValueError):
                build_temporal_evidence("memory", event_at=invalid)
        with self.assertRaises(ValueError):
            build_temporal_evidence("memory", event_at="2" * 65)

    def test_builder_rejects_timestamps_that_overflow_utc_range(self):
        with self.assertRaises(ValueError):
            build_temporal_evidence("memory", event_at="0001-01-01T00:00:00+23:59")

    def test_validator_rejects_timestamps_that_overflow_utc_range(self):
        evidence = build_temporal_evidence("memory")
        evidence["source_event_at"] = "0001-01-01T00:00:00+23:59"
        evidence["age_basis"] = "source_event_time"
        with self.assertRaises(ValueError):
            validate_temporal_evidence(evidence)

if __name__ == "__main__": unittest.main()
