"""Validated, timezone-aware recurrence rules for user-created automations.

This module calculates due instants only. It deliberately does not execute work,
create background threads, or bypass workflow approval and execution policies.
"""
from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


Frequency = Literal["daily", "weekly", "monthly"]


def _aware_utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be a timezone-aware datetime.")
    return value.astimezone(timezone.utc)


def _valid_local_instant(day: date, clock: time, zone: ZoneInfo) -> datetime:
    """Resolve wall-clock time: first ambiguous instant, first valid minute in a DST gap."""
    naive = datetime.combine(day, clock.replace(tzinfo=None))
    for offset in range(181):
        candidate = (naive + timedelta(minutes=offset)).replace(tzinfo=zone, fold=0)
        round_trip = candidate.astimezone(timezone.utc).astimezone(zone)
        if round_trip.replace(tzinfo=None) == candidate.replace(tzinfo=None):
            return candidate
    raise ValueError("local scheduled time could not be resolved in the selected timezone.")


@dataclass(frozen=True)
class RecurrenceRule:
    """A bounded daily, weekly, or monthly wall-clock recurrence."""

    frequency: Frequency
    start_date: date
    local_time: time
    timezone_name: str
    interval: int = 1
    weekdays: tuple[int, ...] = ()
    day_of_month: int | None = None

    def __post_init__(self) -> None:
        if self.frequency not in ("daily", "weekly", "monthly"):
            raise ValueError("frequency must be daily, weekly, or monthly.")
        if not isinstance(self.start_date, date) or isinstance(self.start_date, datetime):
            raise ValueError("start_date must be a calendar date.")
        if not isinstance(self.local_time, time) or self.local_time.tzinfo is not None:
            raise ValueError("local_time must be a timezone-naive wall-clock time.")
        if type(self.interval) is not int or not 1 <= self.interval <= 365:
            raise ValueError("interval must be an integer from 1 to 365.")
        if not isinstance(self.timezone_name, str) or not self.timezone_name.strip():
            raise ValueError("timezone_name must be a non-empty IANA timezone.")
        try:
            ZoneInfo(self.timezone_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("timezone_name must identify an installed IANA timezone.") from exc

        if self.frequency == "weekly":
            values = self.weekdays or (self.start_date.weekday(),)
            if (
                not isinstance(values, tuple) or not values or len(values) > 7
                or any(type(day) is not int or not 0 <= day <= 6 for day in values)
                or len(set(values)) != len(values)
            ):
                raise ValueError("weekdays must be a unique tuple of 0-6 values.")
            object.__setattr__(self, "weekdays", tuple(sorted(values)))
        elif self.weekdays:
            raise ValueError("weekdays are only valid for weekly rules.")

        if self.frequency == "monthly":
            value = self.day_of_month if self.day_of_month is not None else self.start_date.day
            if type(value) is not int or not 1 <= value <= 31:
                raise ValueError("day_of_month must be an integer from 1 to 31.")
            object.__setattr__(self, "day_of_month", value)
        elif self.day_of_month is not None:
            raise ValueError("day_of_month is only valid for monthly rules.")

    def next_after(self, after: datetime) -> datetime:
        """Return the first due instant strictly after the timezone-aware cursor, in UTC."""
        after_utc = _aware_utc(after, "after")
        zone = ZoneInfo(self.timezone_name)
        local_after = after_utc.astimezone(zone)
        first_day = max(self.start_date, local_after.date() - timedelta(days=2))
        horizon = first_day + timedelta(days=366 * 5 + 2)

        day = first_day
        while day <= horizon:
            if self._matches(day):
                local_due = _valid_local_instant(day, self.local_time, zone)
                due_utc = local_due.astimezone(timezone.utc)
                if due_utc > after_utc:
                    return due_utc
            day += timedelta(days=1)
        raise ValueError("no recurrence occurrence found within the five-year horizon.")

    def _matches(self, day: date) -> bool:
        if day < self.start_date:
            return False
        if self.frequency == "daily":
            return (day - self.start_date).days % self.interval == 0
        if self.frequency == "weekly":
            start_week = self.start_date - timedelta(days=self.start_date.weekday())
            candidate_week = day - timedelta(days=day.weekday())
            elapsed_weeks = (candidate_week - start_week).days // 7
            return elapsed_weeks % self.interval == 0 and day.weekday() in self.weekdays
        months = (day.year - self.start_date.year) * 12 + day.month - self.start_date.month
        return (
            months >= 0 and months % self.interval == 0
            and day.day == self.day_of_month
            and day.day <= monthrange(day.year, day.month)[1]
        )
