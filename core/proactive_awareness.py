"""Bounded, privacy-preserving operational awareness snapshots.

This module summarizes caller-supplied observations only. It performs no
polling, persistence, task mutation, worker control, or notification delivery.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


_TASK_STATES = frozenset({"queued", "pending", "running", "completed", "failed", "cancelled"})
_WORKER_STATES = frozenset({"active", "idle", "stale", "offline", "failed", "stopped"})
_MAX_OBSERVATIONS = 100
_MAX_TEXT = 200


@dataclass(frozen=True)
class OperationalAwarenessSnapshot:
    """Small, display-safe context block for the assistant."""

    mode: str
    uncertainty: str
    known_context: tuple[str, ...]
    recent_events: tuple[str, ...]


@dataclass(frozen=True)
class OperationalAwareness:
    """Snapshot plus actionable attention items, without raw task payloads."""

    snapshot: OperationalAwarenessSnapshot
    attention_items: tuple[str, ...]


def _bounded_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or len(value) > _MAX_TEXT or "\x00" in value:
        raise ValueError(f"{field} must be bounded text")
    return value.strip()


def _aware_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be an ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def build_operational_awareness(
    *,
    current_goal: str,
    tasks: list[Any] | tuple[Any, ...],
    workers: list[Any] | tuple[Any, ...],
    now: datetime | None = None,
) -> OperationalAwareness:
    """Build a deterministic snapshot from at most 100 validated observations.

    Only identifiers needed to describe attention items are rendered. Task
    results and worker metadata are deliberately never read or serialized.
    """
    goal = _bounded_text(current_goal, "current_goal")
    if not isinstance(tasks, (list, tuple)) or not isinstance(workers, (list, tuple)):
        raise ValueError("tasks and workers must be lists or tuples")
    if len(tasks) + len(workers) > _MAX_OBSERVATIONS:
        raise ValueError("operational observation limit exceeded")
    observed_at = now or datetime.now(timezone.utc)
    if not isinstance(observed_at, datetime) or observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    observed_at = observed_at.astimezone(timezone.utc)

    attention: list[str] = []
    events: list[str] = []
    running = queued = failed = 0
    stale_workers = 0

    for task in tasks:
        state = getattr(task, "state", None)
        task_id = _bounded_text(getattr(task, "task_id", None), "task_id")
        task_name = _bounded_text(getattr(task, "name", None), "task name")
        if state not in _TASK_STATES:
            raise ValueError("task state is unsupported")
        if not task_id or not task_name:
            raise ValueError("task identifiers and names must be non-empty")
        if state == "running":
            running += 1
            lease = getattr(task, "lease_expires_at", None)
            if lease is not None and _aware_datetime(lease, "lease_expires_at") <= observed_at:
                attention.append(f"{task_name} has an expired worker lease")
        elif state in {"queued", "pending"}:
            queued += 1
        elif state == "failed":
            failed += 1
            attention.append(f"{task_name} is failed")
        if state in {"completed", "failed", "cancelled"}:
            events.append(f"{task_name} is {state}")

    for worker in workers:
        worker_id = _bounded_text(getattr(worker, "worker_id", None), "worker_id")
        status = getattr(worker, "status", None)
        if not worker_id or status not in _WORKER_STATES:
            raise ValueError("worker identity or status is invalid")
        if status == "stale":
            stale_workers += 1
            attention.append(f"{worker_id} is stale")
        elif status in {"offline", "failed"}:
            attention.append(f"{worker_id} is {status}")

    if not tasks and not workers:
        uncertainty = "unknown"
    elif any(getattr(task, "lease_expires_at", None) for task in tasks if getattr(task, "state", None) == "running") or workers:
        uncertainty = "medium"
    else:
        uncertainty = "low"

    known = []
    if goal:
        known.append(f"Current goal: {goal}")
    known.append(f"Tasks: {running} running, {queued} queued, {failed} failed")
    known.append(f"Workers observed: {len(workers)}")
    if stale_workers:
        known.append(f"Stale workers: {stale_workers}")

    return OperationalAwareness(
        snapshot=OperationalAwarenessSnapshot(
            mode="background",
            uncertainty=uncertainty,
            known_context=tuple(known),
            recent_events=tuple(events[-20:]),
        ),
        attention_items=tuple(attention[:50]),
    )
