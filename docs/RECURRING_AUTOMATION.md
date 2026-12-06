# Recurring automation rules

Yuki's recurring automation foundation begins with a deterministic recurrence
calculator in automation.recurrence. It supports daily, weekly, and monthly
wall-clock schedules with IANA time zones.

## Semantics

- The schedule start_date anchors daily and weekly intervals.
- Weekly weekdays use Monday=0 through Sunday=6. If omitted, the start
  date's weekday is used.
- Monthly schedules use day_of_month; months without that calendar day are
  skipped rather than clamped to month-end.
- The next occurrence is strictly later than the supplied timezone-aware
  cursor and is returned as UTC.
- During a fall-back ambiguity, the first wall-clock occurrence is selected.
  During a spring-forward gap, the occurrence moves forward to the first valid
  minute.
- Search is bounded to five years. Invalid time zones and naive datetimes are
  rejected.

This module only calculates schedule instants. It does not create background
workers, execute workflows, replay interrupted runs, or grant approval. The
next increment should persist schedule definitions and due-run idempotency
keys, then connect claims to the existing workflow store and its approval
boundary.
