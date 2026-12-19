"""Bounded, privacy-preserving operational awareness from trusted runtime observations.

This module summarizes task and worker state for advisory context only. It never
executes tasks, changes leases, or copies task results/worker metadata into memory.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


_ALLOWED_TASK_STATES = {
    "queued", "running", "blocked", "waiting", "succeeded", "completed",
    "failed", "cancelled",
}
_ALLOWED_WORKER_STATES = {
    "active", "idle", "starting", "draining", "stale", "stopped",
    "offline", "failed", "disabled",
}


@dataclass(frozen=True)
class AwarenessSnapshot:
    """Small, sanitized context suitable for an advisory planning prompt."""

    mode: str
    uncertainty: str
    known_context: tuple[str, ...]
    recent_events: tuple[str, ...]


@dataclass(frozen=True)
class OperationalAwareness:
    """Advisory snapshot plus bounded attention items."""

    snapshot: AwarenessSnapshot
    attention_items: tuple[str, ...]


def _bounded_text(value: Any, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    value = value.strip()
    if not value or len(value) > limit or any(ord(char) < 32 for char in value):
        raise ValueError(f"{field} is invalid")
    return value


def _aware_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        raise ValueError("lease timestamp is invalid")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("lease timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("lease timestamp must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def build_operational_awareness(
    *,
    current_goal: str,
    tasks: list[Any],
    workers: list[Any],
    now: datetime | None = None,
) -> OperationalAwareness:
    """Build a privacy-safe advisory snapshot from bounded task/worker observations."""
    if not isinstance(current_goal, str) or len(current_goal) > 240:
        raise ValueError("current_goal must be bounded text")
    goal = current_goal.strip()
    if any(ord(char) < 32 for char in goal):
        raise ValueError("current_goal contains control characters")
    if not isinstance(tasks, (list, tuple)) or len(tasks) > 100:
        raise ValueError("tasks must contain at most 100 observations")
    if not isinstance(workers, (list, tuple)) or len(workers) > 50:
        raise ValueError("workers must contain at most 50 observations")
    instant = now or datetime.now(timezone.utc)
    if not isinstance(instant, datetime) or instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    instant = instant.astimezone(timezone.utc)

    attention: list[str] = []
    for task in tasks:
        if task is None:
            raise ValueError("task observation is invalid")
        name = _bounded_text(getattr(task, "name", None), "task name", 160)
        state = getattr(task, "state", None)
        if not isinstance(state, str) or state not in _ALLOWED_TASK_STATES:
            raise ValueError("task state is invalid")
        lease = getattr(task, "lease_expires_at", None)
        if lease is not None:
            expiry = _aware_timestamp(lease)
            if state == "running" and expiry <= instant:
                attention.append(f"Task {name} has an expired worker lease.")
        if state == "failed":
            attention.append(f"Task {name} is failed.")

    for worker in workers:
        if worker is None:
            raise ValueError("worker observation is invalid")
        worker_id = _bounded_text(getattr(worker, "worker_id", None), "worker id", 128)
        status = getattr(worker, "status", None)
        if not isinstance(status, str) or status not in _ALLOWED_WORKER_STATES:
            raise ValueError("worker status is invalid")
        if status == "stale":
            attention.append(f"{worker_id} is stale.")
        elif status == "failed":
            attention.append(f"{worker_id} is failed.")

    # Do not serialize task results, worker metadata, credentials, or active
    # worker identifiers into the prompt-facing snapshot.
    known: list[str] = []
    if goal:
        known.append(f"Current goal: {goal}")
    if tasks:
        known.append(f"{len(tasks)} task observations are available.")
    if workers:
        known.append(f"{len(workers)} worker observations are available.")
    if attention:
        uncertainty = "medium"
    elif tasks or workers:
        uncertainty = "low"
    else:
        uncertainty = "unknown"
    snapshot = AwarenessSnapshot(
        mode="background" if tasks or workers else "idle",
        uncertainty=uncertainty,
        known_context=tuple(known[:8]),
        recent_events=tuple(
            f"{len(attention)} operational attention item(s) require review."
            for _ in (0,) if attention
        ),
    )
    return OperationalAwareness(snapshot=snapshot, attention_items=tuple(attention[:100]))
