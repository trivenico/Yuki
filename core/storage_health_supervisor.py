"""Explicit, bounded lifecycle supervisor for storage health probes.

Construction is inert. start() performs synchronous initial checks before
starting periodic checks. stop() joins the worker and withdraws routes before
the caller closes the underlying resources.
"""
from __future__ import annotations

from threading import Event, RLock, Thread
from typing import Callable, Mapping

from core.storage_health import StorageHealthController, StorageHealthResult


class StorageHealthSupervisor:
    def __init__(
        self,
        controller: StorageHealthController,
        probes: Mapping[str, Callable[[], bool]],
        *,
        interval_seconds: float = 30.0,
    ) -> None:
        if not isinstance(controller, StorageHealthController):
            raise TypeError("controller_must_be_storage_health_controller")
        if not isinstance(probes, Mapping) or not probes:
            raise ValueError("storage_health_probes_required")
        if isinstance(interval_seconds, bool) or not isinstance(interval_seconds, (int, float)):
            raise TypeError("interval_seconds_must_be_numeric")
        if not 1.0 <= float(interval_seconds) <= 3600.0:
            raise ValueError("interval_seconds_out_of_range")
        normalized: dict[str, Callable[[], bool]] = {}
        for route_id, probe in probes.items():
            if not isinstance(route_id, str) or not route_id or route_id != route_id.strip():
                raise ValueError("invalid_storage_route_id")
            if not callable(probe):
                raise TypeError("storage_health_probe_must_be_callable")
            normalized[route_id] = probe
        self._controller = controller
        self._probes = normalized
        self._interval = float(interval_seconds)
        self._stop_event = Event()
        self._lock = RLock()
        self._thread: Thread | None = None
        self._started = False
        self._stopped = False

    def start(self) -> tuple[StorageHealthResult, ...]:
        """Register and check every route before periodic monitoring begins."""
        with self._lock:
            if self._started or self._stopped:
                raise RuntimeError("storage_health_supervisor_cannot_be_restarted")
            registered: list[str] = []
            try:
                for route_id, probe in self._probes.items():
                    self._controller.register_probe(route_id, probe)
                    registered.append(route_id)
                results = tuple(self._controller.check(route_id) for route_id in registered)
            except Exception:
                for route_id in reversed(registered):
                    try:
                        self._controller.withdraw(route_id)
                    except Exception:
                        pass
                self._stopped = True
                raise
            self._started = True
            self._thread = Thread(
                target=self._run,
                name="yuki-storage-health",
                daemon=True,
            )
            try:
                self._thread.start()
            except Exception:
                # A failed thread launch must not leave registered routes
                # healthy without their promised periodic monitor.
                self._stop_event.set()
                for route_id in reversed(registered):
                    try:
                        self._controller.withdraw(route_id)
                    except Exception:
                        pass
                self._thread = None
                self._stopped = True
                raise
            return results

    def snapshot(self) -> tuple[StorageHealthResult, ...]:
        """Return the controller's latest per-route health observations."""
        return self._controller.snapshot()

    def _run(self) -> None:
        while not self._stop_event.wait(self._interval):
            for route_id in self._probes:
                if self._stop_event.is_set():
                    return
                try:
                    self._controller.check(route_id)
                except KeyError:
                    return
                except Exception:
                    # An unexpected controller/registry failure means the
                    # monitor can no longer prove route health. Stop monitoring
                    # and withdraw every route rather than leave stale healthy
                    # registrations available to the router.
                    self._stop_event.set()
                    for candidate in reversed(tuple(self._probes)):
                        try:
                            self._controller.withdraw(candidate)
                        except Exception:
                            # Best-effort withdrawal; the deployment must keep
                            # underlying resources open if shutdown is unclean.
                            pass
                    return

    def stop(self, *, timeout_seconds: float = 10.0) -> bool:
        """Stop checks and withdraw routes; False means resources must stay open."""
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise TypeError("timeout_seconds_must_be_numeric")
        if not 0.0 < float(timeout_seconds) <= 300.0:
            raise ValueError("timeout_seconds_out_of_range")
        with self._lock:
            if self._stopped:
                return True
            if not self._started:
                self._stopped = True
                return True
            self._stop_event.set()
            thread = self._thread
        if thread is not None:
            thread.join(float(timeout_seconds))
            if thread.is_alive():
                return False
        with self._lock:
            for route_id in reversed(tuple(self._probes)):
                try:
                    self._controller.withdraw(route_id)
                except KeyError:
                    pass
            self._stopped = True
            self._thread = None
        return True
