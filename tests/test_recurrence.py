import unittest
from datetime import date, datetime, time, timezone

from automation.recurrence import RecurrenceRule


class RecurrenceRuleTests(unittest.TestCase):
    def rule(self, **overrides):
        values = {
            "frequency": "daily",
            "start_date": date(2026, 1, 1),
            "local_time": time(9, 30),
            "timezone_name": "UTC",
        }
        values.update(overrides)
        return RecurrenceRule(**values)

    def test_daily_returns_strictly_later_occurrence(self):
        self.assertEqual(
            self.rule().next_after(datetime(2026, 1, 1, 9, 30, tzinfo=timezone.utc)),
            datetime(2026, 1, 2, 9, 30, tzinfo=timezone.utc),
        )

    def test_daily_interval_is_anchored_to_start_date(self):
        self.assertEqual(
            self.rule(interval=2).next_after(datetime(2026, 1, 1, 10, tzinfo=timezone.utc)),
            datetime(2026, 1, 3, 9, 30, tzinfo=timezone.utc),
        )

    def test_weekly_selected_days_and_interval(self):
        rule = self.rule(frequency="weekly", start_date=date(2026, 1, 5), weekdays=(0, 2), interval=2)
        self.assertEqual(
            rule.next_after(datetime(2026, 1, 6, tzinfo=timezone.utc)),
            datetime(2026, 1, 7, 9, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(
            rule.next_after(datetime(2026, 1, 7, 10, tzinfo=timezone.utc)),
            datetime(2026, 1, 19, 9, 30, tzinfo=timezone.utc),
        )

    def test_monthly_skips_months_without_requested_day(self):
        rule = self.rule(frequency="monthly", start_date=date(2026, 1, 31), day_of_month=31)
        self.assertEqual(
            rule.next_after(datetime(2026, 1, 31, 10, tzinfo=timezone.utc)),
            datetime(2026, 3, 31, 9, 30, tzinfo=timezone.utc),
        )

    def test_timezone_and_daylight_saving_are_applied(self):
        rule = self.rule(start_date=date(2026, 3, 28), local_time=time(9), timezone_name="Europe/London")
        self.assertEqual(
            rule.next_after(datetime(2026, 3, 28, 10, tzinfo=timezone.utc)),
            datetime(2026, 3, 29, 8, tzinfo=timezone.utc),
        )

    def test_nonexistent_spring_forward_time_moves_to_first_valid_minute(self):
        rule = self.rule(start_date=date(2026, 3, 29), local_time=time(1, 30), timezone_name="Europe/London")
        self.assertEqual(
            rule.next_after(datetime(2026, 3, 28, tzinfo=timezone.utc)),
            datetime(2026, 3, 29, 1, tzinfo=timezone.utc),
        )

    def test_ambiguous_fall_back_time_uses_first_occurrence(self):
        rule = self.rule(start_date=date(2026, 10, 25), local_time=time(1, 30), timezone_name="Europe/London")
        self.assertEqual(
            rule.next_after(datetime(2026, 10, 24, tzinfo=timezone.utc)),
            datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc),
        )

    def test_rejects_naive_cursor_and_invalid_rules(self):
        with self.assertRaises(ValueError):
            self.rule().next_after(datetime(2026, 1, 1))
        with self.assertRaises(ValueError):
            self.rule(interval=True)
        with self.assertRaises(ValueError):
            self.rule(timezone_name="Not/AZone")
        with self.assertRaises(ValueError):
            self.rule(frequency="weekly", weekdays=(0, 0))
        with self.assertRaises(ValueError):
            self.rule(frequency="monthly", day_of_month=32)

    def test_rejects_frequency_specific_fields_on_wrong_rule(self):
        with self.assertRaises(ValueError):
            self.rule(weekdays=(0,))
        with self.assertRaises(ValueError):
            self.rule(day_of_month=1)


if __name__ == "__main__":
    unittest.main()
