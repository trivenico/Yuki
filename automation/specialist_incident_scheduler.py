"""Supervised, leased scheduler for specialist reliability incident scans.

The host owns this worker's lifecycle. Construction and import never start threads.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from threading import RLock
from time import monotonic
import threading
import weakref

from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.specialist_incident_projector import SpecialistIncidentNotificationProjector
from automation.proactive_notification_worker import ProactiveNotificationWorker


@dataclass(frozen=True)
class IncidentScanCycle:
    state: str
    created: int = 0
    updated: int = 0
    recovered: int = 0
    projected: int = 0
    dispatched: int = 0


class SpecialistIncidentSchedulerWorker:
    """Poll a durable scan schedule and evaluate incidents under a lease."""

    def __init__(
        self, store: SpecialistToolAuditStore, *, worker_id: str,
        poll_interval_seconds: float = 5.0, lease_seconds: int = 60,
        notification_projector: SpecialistIncidentNotificationProjector | None = None,
        notification_worker: ProactiveNotificationWorker | None = None,
    ) -> None:
        if not isinstance(store, SpecialistToolAuditStore):
            raise TypeError("store must be a SpecialistToolAuditStore")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id_invalid")
        if isinstance(poll_interval_seconds, bool) or not isinstance(poll_interval_seconds, (int, float)) or not 0.1 <= poll_interval_seconds <= 300:
            raise ValueError("poll_interval_seconds_invalid")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds_invalid")
        if notification_projector is not None and not isinstance(
            notification_projector, SpecialistIncidentNotificationProjector
        ):
            raise TypeError("notification_projector_invalid")
        if notification_worker is not None and not isinstance(
            notification_worker, ProactiveNotificationWorker
        ):
            raise TypeError("notification_worker_invalid")
        if (notification_projector is None) != (notification_worker is None):
            raise ValueError("notification projector and dispatcher must be configured together")
        if notification_projector is not None and (
            notification_worker.store is not notification_projector.alert_store
        ):
            raise ValueError("notification dispatcher and projector must share the same alert store")
        self.store = store
        self.notification_projector = notification_projector
        self.notification_worker = notification_worker
        self.worker_id = worker_id.strip()
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.lease_seconds = lease_seconds
        self._lock = threading.Lock()
        self._deployment_lock = RLock()
        self._deployment_ref = None
        self._cycles = 0
        self._last_error_code = None

    def run_once(self, *, now: datetime | None = None) -> IncidentScanCycle:
        lease = self.store.claim_due_incident_scan(
            worker_id=self.worker_id, now=now, lease_seconds=self.lease_seconds,
        )
        if lease is None:
            return IncidentScanCycle("not_due")
        try:
            result = self.store.evaluate_reliability_incidents(now=now)
            projected = self.notification_projector.run_once(now=now) if self.notification_projector else {}
            dispatched = self.notification_worker.run_once(now=now) if self.notification_worker else None
            self.store.complete_incident_scan(lease_token=lease["lease_token"], now=now)
            with self._lock:
                self._cycles += 1
                self._last_error_code = None
            return IncidentScanCycle(
                "completed", len(result["created"]), len(result["updated"]),
                len(result["recovered"]),
                projected.get("notifications_enqueued", 0),
                dispatched.delivered if dispatched is not None else 0,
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
            "notification_pipeline": {
                "configured": self.notification_projector is not None,
                "projector": "enabled" if self.notification_projector is not None else "not_configured",
                "dispatcher": "enabled" if self.notification_worker is not None else "not_configured",
                "owner_batch_size": len(self.notification_worker.owner_ids) if self.notification_worker else 0,
            },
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


class SpecialistIncidentSchedulerDeployment:
    """Explicit host-process lifecycle for the incident scheduler worker.

    The injected adapter must provide create_stop_event(), create_ready_event(),
    and start(target, *, stop_event, ready_event, worker_id). Returned handles
    must expose is_alive() and join(timeout). No process starts during import
    or object construction.
    """

    def __init__(
        self, worker: SpecialistIncidentSchedulerWorker, process_adapter, *,
        worker_id: str | None = None, readiness_timeout_seconds: float = 15.0,
        join_timeout_seconds: float = 10.0,
    ) -> None:
        if not isinstance(worker, SpecialistIncidentSchedulerWorker):
            raise TypeError("worker_invalid")
        for name in ("create_stop_event", "create_ready_event", "start"):
            if not callable(getattr(process_adapter, name, None)):
                raise TypeError("process_adapter_invalid")
        for name, value in (("readiness_timeout_seconds", readiness_timeout_seconds),
                            ("join_timeout_seconds", join_timeout_seconds)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.1 <= value <= 300:
                raise ValueError(name + "_invalid")
        selected_id = worker_id or worker.worker_id
        if not isinstance(selected_id, str) or not selected_id.strip() or len(selected_id) > 200 or "\x00" in selected_id:
            raise ValueError("worker_id_invalid")
        self.worker = worker
        with worker._deployment_lock:
            existing = (
                worker._deployment_ref()
                if worker._deployment_ref is not None else None
            )
            if existing is not None:
                raise ValueError("incident_scheduler_worker_already_has_deployment")
            worker._deployment_ref = weakref.ref(self)
        self.process_adapter = process_adapter
        self.worker_id = selected_id.strip()
        self.readiness_timeout_seconds = float(readiness_timeout_seconds)
        self.join_timeout_seconds = float(join_timeout_seconds)
        self._lock = RLock()
        self._handle = None
        self._stop_event = None
        self._status = "stopped"

    def start(self) -> dict:
        with self._lock:
            if self._handle is not None and self._handle.is_alive():
                return self.health()
            stop_event = self.process_adapter.create_stop_event()
            ready_event = self.process_adapter.create_ready_event()
            if not all(callable(getattr(stop_event, name, None))
                       for name in ("set", "is_set", "wait")):
                raise TypeError("process_stop_event_invalid")
            if not callable(getattr(ready_event, "set", None)) or not callable(
                getattr(ready_event, "wait", None)
            ):
                raise TypeError("process_ready_event_invalid")

            def run_worker():
                ready_event.set()
                return self.worker.run_forever(stop_event)

            handle = self.process_adapter.start(
                run_worker, stop_event=stop_event, ready_event=ready_event,
                worker_id=self.worker_id,
            )
            if not callable(getattr(handle, "is_alive", None)) or not callable(
                getattr(handle, "join", None)
            ):
                stop_event.set()
                raise TypeError("process_handle_invalid")
            if not handle.is_alive():
                handle.join(0)
                raise RuntimeError("incident_scheduler_process_failed_to_start")
            self._handle, self._stop_event = handle, stop_event
            self._status = "starting"
        deadline = monotonic() + self.readiness_timeout_seconds
        while monotonic() < deadline:
            if ready_event.wait(min(0.05, max(0.0, deadline - monotonic()))):
                if not handle.is_alive():
                    handle.join(0)
                    with self._lock:
                        self._status = "exited"
                    raise RuntimeError("incident_scheduler_exited_during_startup")
                with self._lock:
                    self._status = "running"
                return self.health()
            if not handle.is_alive():
                handle.join(0)
                with self._lock:
                    self._status = "exited"
                raise RuntimeError("incident_scheduler_exited_before_ready")
        stop_event.set()
        handle.join(self.join_timeout_seconds)
        with self._lock:
            self._status = "readiness_timeout" if handle.is_alive() else "stopped"
        raise TimeoutError("incident_scheduler_readiness_timeout")

    def stop(self) -> dict:
        with self._lock:
            handle, stop_event = self._handle, self._stop_event
            if handle is None:
                self._status = "stopped"
                return self.health()
            stop_event.set()
        handle.join(self.join_timeout_seconds)
        with self._lock:
            alive = handle.is_alive()
            self._status = "stopping" if alive else "stopped"
            if not alive:
                self._handle = None
                self._stop_event = None
        return self.health()

    def health(self) -> dict:
        with self._lock:
            handle = self._handle
            status = self._status
            alive = bool(handle and handle.is_alive())
        if status == "running" and not alive:
            status = "exited"
        return {
            "status": status,
            "worker_id": self.worker_id,
            "process_alive": alive,
            "worker": self.worker.health,
        }
