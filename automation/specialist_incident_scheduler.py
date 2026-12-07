"""Supervised, leased scheduler for specialist reliability incident scans.

The host owns this worker's lifecycle. Construction and import never start threads.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import threading

from automation.specialist_tool_audit import SpecialistToolAuditStore


@dataclass(frozen=True)
class IncidentScanCycle:
    state: str
    created: int = 0
    updated: int = 0
    recovered: int = 0


class SpecialistIncidentSchedulerWorker:
    """Poll a durable scan schedule and evaluate incidents under a lease."""

    def __init__(
        self, store: SpecialistToolAuditStore, *, worker_id: str,
        poll_interval_seconds: float = 5.0, lease_seconds: int = 60,
    ) -> None:
        if not isinstance(store, SpecialistToolAuditStore):
            raise TypeError("store must be a SpecialistToolAuditStore")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id_invalid")
        if isinstance(poll_interval_seconds, bool) or not isinstance(poll_interval_seconds, (int, float)) or not 0.1 <= poll_interval_seconds <= 300:
            raise ValueError("poll_interval_seconds_invalid")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds_invalid")
        self.store = store
        self.worker_id = worker_id.strip()
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.lease_seconds = lease_seconds
        self._lock = threading.Lock()
        self._cycles = 0
        self._last_error_code = None

    def run_once(self, *, now: datetime | None = None) -> IncidentScanCycle:
        lease = self.store.claim_due_incident_scan(
            worker_id=self.worker_id, now=now, lease_seconds=self.lease_seconds,
        )
        if lease is None:
            return IncidentScanCycle("not_due")
        try:
            result = self.store.evaluate_reliability_incidents()
            self.store.complete_incident_scan(lease_token=lease["lease_token"], now=now)
            with self._lock:
                self._cycles += 1
                self._last_error_code = None
            return IncidentScanCycle(
                "completed", len(result["created"]), len(result["updated"]),
                len(result["recovered"]),
            )
        except Exception as exc:
            try:
                self.store.fail_incident_scan(lease_token=lease["lease_token"], now=now)
            except Exception:
                pass
            with self._lock:
                self._last_error_code = type(exc).__name__
            return IncidentScanCycle("retry_scheduled")

    @property
    def health(self) -> dict:
        with self._lock:
            cycles, error = self._cycles, self._last_error_code
        return {
            "status": "degraded" if error else "ready",
            "worker_id": self.worker_id,
            "completed_cycles": cycles,
            "last_error_code": error,
            "schedule": self.store.get_incident_scan_schedule(),
        }

    def run_forever(self, stop_event: threading.Event, on_health=None) -> None:
        if not hasattr(stop_event, "wait") or not callable(stop_event.wait):
            raise TypeError("stop_event must provide wait(timeout)")
        try:
            while not stop_event.is_set():
                self.run_once()
                if on_health is not None:
                    on_health(self.health)
                if stop_event.wait(self.poll_interval_seconds):
                    break
        finally:
            if on_health is not None:
                on_health(self.health)
