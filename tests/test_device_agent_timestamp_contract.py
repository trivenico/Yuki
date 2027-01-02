"""Timestamp contract tests for device-agent persistence."""

from datetime import datetime, timedelta, timezone
import unittest

from core.device_agent import _stamp


class DeviceAgentTimestampContractTests(unittest.TestCase):
    def test_rejects_naive_datetime(self):
        with self.assertRaisesRegex(
            ValueError, "clock_must_return_timezone_aware_datetime"
        ):
            _stamp(datetime(2027, 1, 2, 12, 0, 0))

    def test_rejects_non_datetime_values(self):
        for value in (None, "2027-01-02T12:00:00Z", 123):
            with self.subTest(value=value), self.assertRaisesRegex(
                ValueError, "clock_must_return_timezone_aware_datetime"
            ):
                _stamp(value)

    def test_normalizes_aware_datetime_to_utc(self):
        value = datetime(
            2027, 1, 2, 15, 0, 0,
            tzinfo=timezone(timedelta(hours=3)),
        )
        self.assertEqual(_stamp(value), "2027-01-02T12:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
