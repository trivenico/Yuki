"""Host-driven polling supervisor for authorized delegated-plan monitoring.

The host owns the durable subscription registry and supplies a bounded reader.
This module never enumerates tenants, dispatches tasks, grants approval, or starts
a thread at import/construction time.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import Event, Lock
from time import monotonic
from typing import Callable, Iterable


@dataclass(frozen=True)
class MonitoredPlan:
    owner_id: str
    plan_id: str


@dataclass(frozen=True)
class PlanMonitorFailure:
    owner_id: str
    plan_id: str
    error_type: str


@dataclass(frozen=True)
class PlanMonitorEvent:
    """Low-cardinality operational event; deliberately contains no tenant IDs."""

    event_type: str
    plans_seen: int = 0
    plans_polled: int = 0
    failure_count: int = 0
    error_type: str | None = None


@dataclass(frozen=True)
class PlanMonitorCycle:
    plans_seen: int
    plans_polled: int
    failures: tuple[PlanMonitorFailure, ...]


class AgentPlanMonitorSupervisor:
    """Run bounded monitor cycles from a trusted host-owned plan registry."""

    def __init__(
        self,
        monitor: object,
        list_monitored_plans: Callable[[], Iterable[object]],
        *,
        poll_interval_seconds: float = 2.0,
        max_plans_per_cycle: int = 100,
        observe: Callable[[PlanMonitorEvent], None] | None = None,
        max_backoff_seconds: float = 60.0,
    ) -> None:
        if not callable(getattr(monitor, "poll", None)):
            raise TypeError("monitor must expose a callable poll method")
        if not callable(list_monitored_plans):
            raise TypeError("a trusted monitored-plan registry reader is required")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not 0.1 <= poll_interval_seconds <= 300
        ):
            raise ValueError("poll_interval_seconds must be between 0.1 and 300 seconds")
        if type(max_plans_per_cycle) is not int or not 1 <= max_plans_per_cycle <= 1000:
            raise ValueError("max_plans_per_cycle must be between 1 and 1000")
        if observe is not None and not callable(observe):
            raise TypeError("observe must be callable when configured")
        if (
            isinstance(max_backoff_seconds, bool)
            or not isinstance(max_backoff_seconds, (int, float))
            or not poll_interval_seconds <= max_backoff_seconds <= 3600
        ):
            raise ValueError("max_backoff_seconds must be between poll interval and 3600")
        self.monitor = monitor
        self.list_monitored_plans = list_monitored_plans
        self.observe = observe
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.max_backoff_seconds = float(max_backoff_seconds)
        self.max_plans_per_cycle = max_plans_per_cycle
        self._stop = Event()
        self._cycle_lock = Lock()
        self._state_lock = Lock()
        self._running = False
        self._closed = False
        self._last_cycle: PlanMonitorCycle | None = None
        self._last_error_type: str | None = None
        self._cycles_started = 0
        self._cycles_completed = 0
        self._cycles_failed = 0
        self._plans_seen_total = 0
        self._plans_polled_total = 0
        self._plan_failures_total = 0
        self._observer_failures_total = 0
        self._last_cycle_duration_seconds = 0.0
        self._consecutive_failed_cycles = 0
        self._current_backoff_seconds = self.poll_interval_seconds
        self._has_successful_cycle = False

    @staticmethod
    def _validated_plans(value: object, limit: int) -> tuple[MonitoredPlan, ...]:
        if not isinstance(value, (tuple, list)):
            raise TypeError("monitored-plan registry must return a tuple or list")
        if len(value) > limit:
            raise ValueError("monitored-plan registry exceeded the configured cycle limit")
        result: list[MonitoredPlan] = []
        seen: set[tuple[str, str]] = set()
        for item in value:
            try:
                owner_id, plan_id = item.owner_id, item.plan_id
            except AttributeError as exc:
                raise TypeError(
                    "registry entries must expose owner_id and plan_id"
                ) from exc
            if (
                not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 200 or "\x00" in owner_id
                or not isinstance(plan_id, str) or not plan_id.strip()
                or len(plan_id) > 128 or "\x00" in plan_id
            ):
                raise ValueError("registry returned an invalid owner/plan reference")
            normalized = (owner_id.strip(), plan_id.strip())
            if normalized in seen:
                raise ValueError("registry returned duplicate owner/plan references")
            seen.add(normalized)
            result.append(MonitoredPlan(*normalized))
        return tuple(result)

    def _emit(self, event: PlanMonitorEvent) -> None:
        """Send aggregate audit/metric events without allowing telemetry to run work."""
        if self.observe is None:
            return
        try:
            self.observe(event)
        except Exception:
            with self._state_lock:
                self._observer_failures_total += 1

    def run_cycle(self) -> PlanMonitorCycle:
        """Poll one bounded snapshot; registry failures fail the cycle closed."""
        if self._stop.is_set():
            return PlanMonitorCycle(0, 0, ())
        if not self._cycle_lock.acquire(blocking=False):
            raise RuntimeError("a plan-monitor cycle is already running")
        started = monotonic()
        with self._state_lock:
            self._cycles_started += 1
        self._emit(PlanMonitorEvent("cycle_started"))
        try:
            try:
                plans = self._validated_plans(
                    self.list_monitored_plans(), self.max_plans_per_cycle,
                )
            except Exception as exc:
                with self._state_lock:
                    self._last_error_type = type(exc).__name__
                    self._cycles_failed += 1
                    self._consecutive_failed_cycles += 1
                    self._current_backoff_seconds = self._backoff_delay()
                self._emit(PlanMonitorEvent("registry_failed", error_type=type(exc).__name__))
                raise
            polled = 0
            failures: list[PlanMonitorFailure] = []
            for item in plans:
                if self._stop.is_set():
                    break
                try:
                    self.monitor.poll(owner_id=item.owner_id, plan_id=item.plan_id)
                    polled += 1
                except Exception as exc:
                    failures.append(PlanMonitorFailure(
                        item.owner_id, item.plan_id, type(exc).__name__,
                    ))
                    self._emit(PlanMonitorEvent(
                        "plan_failed", failure_count=1, error_type=type(exc).__name__,
                    ))
            report = PlanMonitorCycle(len(plans), polled, tuple(failures))
            duration = max(0.0, monotonic() - started)
            with self._state_lock:
                self._last_cycle = report
                self._last_cycle_duration_seconds = duration
                self._plans_seen_total += len(plans)
                self._plans_polled_total += polled
                self._plan_failures_total += len(failures)
                if failures:
                    self._cycles_failed += 1
                    self._consecutive_failed_cycles += 1
                else:
                    self._cycles_completed += 1
                    self._consecutive_failed_cycles = 0
                    self._has_successful_cycle = True
                self._current_backoff_seconds = self._backoff_delay()
                self._last_error_type = (
                    report.failures[0].error_type if report.failures else None
                )
            self._emit(PlanMonitorEvent(
                "cycle_completed", plans_seen=len(plans), plans_polled=polled,
                failure_count=len(failures),
            ))
            return report
        finally:
            with self._state_lock:
                self._last_cycle_duration_seconds = max(0.0, monotonic() - started)
            self._cycle_lock.release()

    def _backoff_delay(self) -> float:
        """Return capped exponential delay based on consecutive failed cycles."""
        if self._consecutive_failed_cycles <= 0:
            return self.poll_interval_seconds
        delay = self.poll_interval_seconds
        for _ in range(self._consecutive_failed_cycles - 1):
            delay = min(self.max_backoff_seconds, delay * 2.0)
            if delay >= self.max_backoff_seconds:
                break
        return min(delay, self.max_backoff_seconds)

    def run_until_shutdown(self) -> None:
        """Run on the host-owned service thread with bounded failure backoff."""
        with self._state_lock:
            if self._closed:
                raise RuntimeError("plan-monitor supervisor is closed")
            if self._running:
                raise RuntimeError("plan-monitor supervisor is already running")
            self._running = True
        try:
            while not self._stop.is_set():
                try:
                    report = self.run_cycle()
                    # Per-plan failures are also service failures for backoff.
                    if report.failures:
                        with self._state_lock:
                            self._current_backoff_seconds = self._backoff_delay()
                    else:
                        with self._state_lock:
                            self._current_backoff_seconds = self.poll_interval_seconds
                except Exception as exc:
                    # A transient registry/storage failure degrades health but
                    # does not permanently terminate the long-lived service.
                    with self._state_lock:
                        self._last_error_type = type(exc).__name__
                        self._current_backoff_seconds = self._backoff_delay()
                with self._state_lock:
                    delay = self._current_backoff_seconds
                self._stop.wait(delay)
        finally:
            with self._state_lock:
                self._running = False
                self._closed = True

    def request_shutdown(self) -> None:
        """Stop starting new cycles and let the current bounded cycle unwind."""
        self._stop.set()

    def health_snapshot(self) -> dict[str, object]:
        with self._state_lock:
            report = self._last_cycle
            running = self._running
            closed = self._closed
            last_error_type = self._last_error_type
            has_successful_cycle = self._has_successful_cycle
            counters = {
                "cycles_started_total": self._cycles_started,
                "cycles_completed_total": self._cycles_completed,
                "cycles_failed_total": self._cycles_failed,
                "plans_seen_total": self._plans_seen_total,
                "plans_polled_total": self._plans_polled_total,
                "plan_failures_total": self._plan_failures_total,
                "observer_failures_total": self._observer_failures_total,
                "last_cycle_duration_seconds": self._last_cycle_duration_seconds,
                "consecutive_failed_cycles": self._consecutive_failed_cycles,
                "current_backoff_seconds": self._current_backoff_seconds,
            }
        return {
            "lifecycle_state": (
                "closed" if closed else "shutdown_requested" if self._stop.is_set()
                else "running" if running else "not_started"
            ),
            "health_state": (
                "degraded" if last_error_type is not None
                else "healthy" if running else "stopped" if closed else "not_started"
            ),
            "readiness_state": (
                "ready" if running and has_successful_cycle and last_error_type is None
                else "not_ready"
            ),
            "last_cycle_plans_seen": 0 if report is None else report.plans_seen,
            "last_cycle_plans_polled": 0 if report is None else report.plans_polled,
            "last_cycle_failure_count": 0 if report is None else len(report.failures),
            "last_error_type": last_error_type,
            **counters,
            "max_plans_per_cycle": self.max_plans_per_cycle,
            "poll_interval_seconds": self.poll_interval_seconds,
            "max_backoff_seconds": self.max_backoff_seconds,
        }

    def close(self) -> None:
        """Request shutdown; the run-loop owner is responsible for joining its thread."""
        self.request_shutdown()
        with self._state_lock:
            if not self._running:
                self._closed = True
