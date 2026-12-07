"""Structured operational reports for specialist worker fleet lifecycle."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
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
    audit_recorded: bool | None = None
    audit_error_code: str | None = None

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


def _record_report(report: WorkerFleetLifecycleReport, audit_store) -> WorkerFleetLifecycleReport:
    if audit_store is None:
        return report
    try:
        audit_store.append(
            operation=report.operation, outcome=report.outcome,
            payload=report.as_dict(), occurred_at=report.timestamp,
        )
        return replace(report, audit_recorded=True)
    except Exception:
        # The lifecycle operation has already happened. Never retry it because
        # audit persistence failed; surface the audit failure separately.
        return replace(report, audit_recorded=False, audit_error_code="audit_write_failed")


def start_worker_fleet_with_report(
    fleet: SpecialistWorkerFleet, *, audit_store=None,
) -> WorkerFleetLifecycleReport:
    if not isinstance(fleet, SpecialistWorkerFleet):
        raise TypeError("worker_fleet_invalid")
    try:
        started = fleet.start_all()
    except WorkerFleetStartupError as exc:
        workers = fleet.health()
        unresolved = tuple(sorted(set(exc.unresolved_worker_ids)))
        report = WorkerFleetLifecycleReport(
            operation="start",
            outcome="failed_with_unresolved" if unresolved else "failed_rolled_back",
            timestamp=_timestamp(),
            started_worker_ids=exc.started_worker_ids,
            stopped_worker_ids=exc.stopped_worker_ids,
            unresolved_worker_ids=unresolved,
            workers=workers,
        )
        return _record_report(report, audit_store)
    report = WorkerFleetLifecycleReport(
        operation="start",
        outcome="started",
        timestamp=_timestamp(),
        started_worker_ids=tuple(item["worker_id"] for item in started),
        stopped_worker_ids=(),
        unresolved_worker_ids=(),
        workers=fleet.health(),
    )
    return _record_report(report, audit_store)


def stop_worker_fleet_with_report(
    fleet: SpecialistWorkerFleet, *, audit_store=None,
) -> WorkerFleetLifecycleReport:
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
    report = WorkerFleetLifecycleReport(
        operation="stop",
        outcome=outcome,
        timestamp=_timestamp(),
        started_worker_ids=(),
        stopped_worker_ids=stopped,
        unresolved_worker_ids=unresolved,
        workers=tuple(results),
    )
    return _record_report(report, audit_store)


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
