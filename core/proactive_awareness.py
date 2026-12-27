"""Evidence-based JARVIS-style operational awareness.

This module combines already-authorized, read-only task and worker summaries.
It never performs polling, changes task state, or treats an observation as
permission to act. Callers remain responsible for authorization at each source.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice
from typing import Iterable
import unicodedata

from core.awareness import AwarenessSnapshot


@dataclass(frozen=True)
class OperationalAwareness:
    snapshot: AwarenessSnapshot
    attention_items: tuple[str, ...]


def _bounded_label(value: object, field: str, *, limit: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{field} must be bounded text.")
    if any(unicodedata.category(char) in {"Cc", "Cf"} for char in value):
        raise ValueError(f"{field} must not contain control or formatting characters.")
    cleaned = value.strip()
    if not allow_empty and not cleaned:
        raise ValueError(f"{field} must not be empty.")
    return cleaned


def _timestamp(value: object, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError(f"{field} must be an ISO timestamp or None.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO timestamp or None.") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone.")
    return parsed


def build_operational_awareness(
    *,
    current_goal: str,
    tasks: Iterable[object],
    workers: Iterable[object],
    now: datetime | None = None,
) -> OperationalAwareness:
    """Build a bounded snapshot from caller-authorized task and worker records.

    Task objects need only expose state, name, task_id, lease_expires_at.
    Worker objects need only expose status and worker_id. No task payload,
    result, worker metadata, credential, or raw event content is copied.
    """
    goal = _bounded_label(current_goal, "current_goal", limit=2000, allow_empty=True)
    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime.")
    if not isinstance(tasks, Iterable) or not isinstance(workers, Iterable):
        raise ValueError("tasks and workers must be iterable.")
    task_rows = list(islice(iter(tasks), 101))
    worker_rows = list(islice(iter(workers), 101))
    if len(task_rows) > 100 or len(worker_rows) > 100:
        raise ValueError("operational awareness is limited to 100 tasks and workers.")

    known: list[str] = []
    events: list[str] = []
    attention: list[str] = []
    active = queued = failed = 0
    expired_running = 0

    for task in task_rows:
        task_id = getattr(task, "task_id", None)
        name = getattr(task, "name", None)
        state = getattr(task, "state", None)
        task_id = _bounded_label(task_id, "task_id", limit=200)
        name = _bounded_label(name, "task name", limit=200)
        state = _bounded_label(state, "task state", limit=40)
        if state not in {
            "queued", "waiting_approval", "running", "succeeded",
            "failed", "cancelled", "interrupted", "blocked",
        }:
            raise ValueError("task summary contains invalid metadata.")
        if state == "running":
            active += 1
            expires = _timestamp(getattr(task, "lease_expires_at", None), "lease_expires_at")
            if expires is not None and expires < current:
                expired_running += 1
                attention.append(f"Task {task_id} ({name}) has an expired worker lease.")
        elif state in {"queued", "waiting_approval"}:
            queued += 1
        elif state in {"failed", "interrupted", "blocked"}:
            failed += 1
            attention.append(f"Task {task_id} ({name}) is {state} and may need review.")

    stale_workers = 0
    degraded_workers = 0
    for worker in worker_rows:
        worker_id = getattr(worker, "worker_id", None)
        status = getattr(worker, "status", None)
        worker_id = _bounded_label(worker_id, "worker_id", limit=200)
        if status not in {"active", "degraded", "stopping", "stopped", "stale"}:
            raise ValueError("worker summary contains an invalid status.")
        if status in {"stale", "stopped"}:
            stale_workers += 1
            attention.append(f"worker {worker_id} is {status}.")
        elif status == "degraded":
            degraded_workers += 1
            attention.append(f"worker {worker_id} is degraded and may need review.")

    known.extend((
        f"Authorized task snapshot: {len(task_rows)} tasks; {active} running; {queued} queued; {failed} failed, interrupted, or blocked.",
        f"Worker snapshot: {len(worker_rows)} workers; {stale_workers} stale or stopped; {degraded_workers} degraded.",
    ))
    if expired_running:
        events.append(f"{expired_running} running task(s) have expired leases.")
    if failed:
        events.append(f"{failed} task(s) need review.")
    if stale_workers:
        events.append(f"{stale_workers} worker(s) are stale or stopped.")
    if degraded_workers:
        events.append(f"{degraded_workers} worker(s) are degraded and may need review.")
    uncertainty = "low" if task_rows or worker_rows else "unknown"
    if expired_running or stale_workers or degraded_workers:
        uncertainty = "medium"

    return OperationalAwareness(
        snapshot=AwarenessSnapshot(
            mode="background",
            current_goal=goal,
            known_context=tuple(known),
            recent_events=tuple(events),
            uncertainty=uncertainty,
        ),
        attention_items=tuple(attention[:20]),
    )

