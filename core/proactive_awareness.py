"""Bounded, privacy-preserving operational awareness snapshots.

This module summarizes explicitly supplied task/worker observations. It never
executes work, sends notifications, or treats observed state as authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable


_TASK_STATES = frozenset({"queued", "running", "completed", "failed", "cancelled"})
_WORKER_STATES = frozenset({"active", "idle", "stale", "stopped", "failed"})
_MAX_OBSERVATIONS = 100
_MAX_GOAL = 500
_MAX_NAME = 160


@dataclass(frozen=True, slots=True)
class OperationalSnapshot:
    mode: str
    uncertainty: str
    known_context: tuple[str, ...]
    recent_events: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OperationalAwareness:
    snapshot: OperationalSnapshot
    attention_items: tuple[str, ...]


def _bounded_text(value: object, field: str, maximum: int, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError(f"{field} must be bounded text")
    normalized = value.strip()
    if not normalized and not allow_empty:
        raise ValueError(f"{field} must not be empty")
    if any(ord(char) < 32 and char not in "\t\n" for char in normalized):
        raise ValueError(f"{field} contains control characters")
    return normalized


def _observations(values: Iterable[object], field: str) -> tuple[object, ...]:
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{field} must be a collection of observations")
    try:
        result = tuple(values)
    except TypeError as exc:
        raise ValueError(f"{field} must be a collection of observations") from exc
    if len(result) > _MAX_OBSERVATIONS:
        raise ValueError(f"{field} exceeds the observation limit")
    return result


def build_operational_awareness(
    *,
    current_goal: str,
    tasks: Iterable[object],
    workers: Iterable[object],
    now: datetime | None = None,
) -> OperationalAwareness:
    """Build a concise snapshot from validated task and worker state only.

    Free-form task results, worker metadata, IDs and secrets are deliberately
    excluded from the rendered context.
    """
    goal = _bounded_text(current_goal, "current_goal", _MAX_GOAL, allow_empty=True)
    observed_at = now or datetime.now(timezone.utc)
    if not isinstance(observed_at, datetime) or observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    observed_at = observed_at.astimezone(timezone.utc)

    task_items = _observations(tasks, "tasks")
    worker_items = _observations(workers, "workers")
    attention: list[str] = []
    events: list[str] = []
    counts = {state: 0 for state in _TASK_STATES}

    for task in task_items:
        state = getattr(task, "state", None)
        if type(state) is not str or state not in _TASK_STATES:
            raise ValueError("task observation has an unknown state")
        name = _bounded_text(getattr(task, "name", None), "task name", _MAX_NAME)
        counts[state] += 1
        if state in {"failed", "cancelled"}:
            attention.append(f"Task {name} is {state}")
        if state == "running":
            lease = getattr(task, "lease_expires_at", None)
            if lease is not None:
                if not isinstance(lease, str):
                    raise ValueError("task lease expiry must be an ISO timestamp")
                try:
                    expiry = datetime.fromisoformat(lease)
                except ValueError as exc:
                    raise ValueError("task lease expiry must be an ISO timestamp") from exc
                if expiry.tzinfo is None or expiry.utcoffset() is None:
                    raise ValueError("task lease expiry must be timezone-aware")
                if expiry.astimezone(timezone.utc) <= observed_at:
                    attention.append(f"Task {name} has an expired worker lease")
        if state in {"queued", "running", "completed", "failed", "cancelled"}:
            events.append(f"Task {name} is {state}")

    for worker in worker_items:
        status = getattr(worker, "status", None)
        if type(status) is not str or status not in _WORKER_STATES:
            raise ValueError("worker observation has an unknown status")
        worker_id = _bounded_text(getattr(worker, "worker_id", None), "worker id", 128)
        if status == "stale":
            attention.append(f"{worker_id} is stale")
        if status in {"failed", "stopped"}:
            attention.append(f"{worker_id} is {status}")

    active_work = counts["queued"] + counts["running"]
    if not task_items and not worker_items:
        uncertainty = "unknown"
        mode = "background"
        known = (("Current goal: " + goal,) if goal else ())
    else:
        uncertainty = "medium" if attention else "low"
        mode = "background" if active_work or worker_items else "idle"
        known_items = []
        if goal:
            known_items.append("Current goal: " + goal)
        known_items.append(
            "Tasks: " + ", ".join(f"{state}={counts[state]}" for state in sorted(counts))
        )
        known_items.append(f"Workers observed: {len(worker_items)}")
        known = tuple(known_items)

    return OperationalAwareness(
        snapshot=OperationalSnapshot(
            mode=mode,
            uncertainty=uncertainty,
            known_context=known,
            recent_events=tuple(events[-20:]),
        ),
        attention_items=tuple(attention[:50]),
    )
