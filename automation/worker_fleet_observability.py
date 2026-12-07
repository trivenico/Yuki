"""Structured operational reports for specialist worker fleet lifecycle."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from automation.specialist_worker_deployment import (
    SpecialistWorkerFleet,
    WorkerFleetStartupError,
)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class WorkerFleetLifecycleReport:
    """Machine-readable outcome of one explicit fleet lifecycle operation."""

    operation: str
    outcome: str
    timestamp: str
    started_worker_ids: tuple[str, ...]
    stopped_worker_ids: tuple[str, ...]
    unresolved_worker_ids: tuple[str, ...]
    workers: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        for key in ("started_worker_ids", "stopped_worker_ids", "unresolved_worker_ids", "workers"):
            result[key] = list(result[key])
        return result


@dataclass(frozen=True)
class WorkerFleetHealthReport:
    """Point-in-time process-liveness summary; not provider or task readiness."""

    status: str
    timestamp: str
    running_count: int
    stopped_count: int
    unresolved_count: int
    workers: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["workers"] = list(result["workers"])
        return result


def start_worker_fleet_with_report(fleet: SpecialistWorkerFleet) -> WorkerFleetLifecycleReport:
    if not isinstance(fleet, SpecialistWorkerFleet):
        raise TypeError("worker_fleet_invalid")
    try:
        started = fleet.start_all()
    except WorkerFleetStartupError as exc:
        workers = fleet.health()
        unresolved = tuple(sorted(set(exc.unresolved_worker_ids)))
        return WorkerFleetLifecycleReport(
            operation="start",
            outcome="failed_with_unresolved" if unresolved else "failed_rolled_back",
            timestamp=_timestamp(),
            started_worker_ids=exc.started_worker_ids,
            stopped_worker_ids=exc.stopped_worker_ids,
            unresolved_worker_ids=unresolved,
            workers=workers,
        )
    return WorkerFleetLifecycleReport(
        operation="start",
        outcome="started",
        timestamp=_timestamp(),
        started_worker_ids=tuple(item["worker_id"] for item in started),
        stopped_worker_ids=(),
        unresolved_worker_ids=(),
        workers=fleet.health(),
    )


def stop_worker_fleet_with_report(fleet: SpecialistWorkerFleet) -> WorkerFleetLifecycleReport:
    if not isinstance(fleet, SpecialistWorkerFleet):
        raise TypeError("worker_fleet_invalid")
    results = fleet.stop_all()
    stopped = tuple(
        item["worker_id"] for item in results if item.get("status") == "stopped"
    )
    unresolved = tuple(
        item["worker_id"] for item in results
        if item.get("status") in ("stopping", "stop_failed")
    )
    outcome = "stopped" if not unresolved else "shutdown_incomplete"
    return WorkerFleetLifecycleReport(
        operation="stop",
        outcome=outcome,
        timestamp=_timestamp(),
        started_worker_ids=(),
        stopped_worker_ids=stopped,
        unresolved_worker_ids=unresolved,
        workers=tuple(results),
    )


def worker_fleet_health_report(fleet: SpecialistWorkerFleet) -> WorkerFleetHealthReport:
    if not isinstance(fleet, SpecialistWorkerFleet):
        raise TypeError("worker_fleet_invalid")
    workers = fleet.health()
    running = sum(item.get("status") == "running" for item in workers)
    stopped = sum(item.get("status") == "not_managed" for item in workers)
    unresolved = len(workers) - running - stopped
    if unresolved or (running and stopped):
        status = "degraded"
    elif running:
        status = "running"
    else:
        status = "stopped"
    return WorkerFleetHealthReport(
        status=status,
        timestamp=_timestamp(),
        running_count=running,
        stopped_count=stopped,
        unresolved_count=unresolved,
        workers=workers,
    )
