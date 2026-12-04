"""Bounded host-owned supervisor for durable tenant delegation recovery."""
from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Callable, Iterable

from automation.tenant_agent_coordinator import TenantAgentCoordinator


@dataclass(frozen=True, slots=True)
class TenantDelegationSupervisorSnapshot:
    state: str
    cycles: int
    recovered_plans: int
    failed_plans: int
    last_error_type: str | None
    consecutive_failures: int
    next_delay_seconds: float
    recovery_decisions_processed: int


class TenantDelegationSupervisor:
    """Poll a trusted bounded plan registry and invoke safe plan recovery.

    The registry callback is trusted host configuration and must return only
    plan IDs visible to the coordinator's bound tenant/principal. This class
    never starts a thread during construction, claims tasks, grants approvals,
    retries failed work, or replays side effects.
    """

    def __init__(
        self, coordinator: TenantAgentCoordinator,
        list_plan_ids: Callable[[], Iterable[str]], *,
        poll_interval_seconds: float = 5.0,
        max_plans_per_cycle: int = 100,
        max_backoff_seconds: float = 300.0,
        observer: Callable[[str, dict], None] | None = None,
        process_recovery_decisions: Callable[[int], int] | None = None,
        max_recovery_decisions_per_cycle: int = 20,
    ):
        if type(coordinator) is not TenantAgentCoordinator:
            raise TypeError("a trusted TenantAgentCoordinator is required")
        if not callable(list_plan_ids):
            raise TypeError("list_plan_ids must be a trusted callable")
        if not isinstance(poll_interval_seconds, (int, float)) or isinstance(poll_interval_seconds, bool) or not 0.1 <= poll_interval_seconds <= 300:
            raise ValueError("poll interval must be between 0.1 and 300 seconds")
        if type(max_plans_per_cycle) is not int or not 1 <= max_plans_per_cycle <= 1000:
            raise ValueError("max_plans_per_cycle must be between 1 and 1000")
        if not isinstance(max_backoff_seconds, (int, float)) or isinstance(max_backoff_seconds, bool) or not poll_interval_seconds <= max_backoff_seconds <= 3600:
            raise ValueError("max backoff must be between poll interval and 3600 seconds")
        if observer is not None and not callable(observer):
            raise TypeError("observer must be callable")
        if process_recovery_decisions is not None and not callable(process_recovery_decisions):
            raise TypeError("process_recovery_decisions must be a trusted callable")
        if type(max_recovery_decisions_per_cycle) is not int or not 1 <= max_recovery_decisions_per_cycle <= 100:
            raise ValueError("max_recovery_decisions_per_cycle must be between 1 and 100")
        self.coordinator = coordinator
        self.list_plan_ids = list_plan_ids
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.max_plans_per_cycle = max_plans_per_cycle
        self.max_backoff_seconds = float(max_backoff_seconds)
        self.observer = observer
        self.process_recovery_decisions = process_recovery_decisions
        self.max_recovery_decisions_per_cycle = max_recovery_decisions_per_cycle
        self._lock = threading.RLock()
        self._recovery_decisions_processed = 0
        self._cycle_lock = threading.Lock()
        self._shutdown = threading.Event()
        self._started = False
        self._cycles = self._recovered = self._failed = 0
        self._last_error_type = None
        self._consecutive_failures = 0
        self._next_delay = self.poll_interval_seconds

    def _emit(self, event: str, payload: dict) -> None:
        if self.observer is None:
            return
        try:
            self.observer(event, dict(payload))
        except Exception:
            return

    @staticmethod
    def _snapshot_ids(raw, limit: int) -> tuple[str, ...]:
        if not isinstance(raw, (tuple, list)) or len(raw) > limit:
            raise ValueError("plan registry must return a bounded tuple or list")
        result = []
        seen = set()
        for plan_id in raw:
            if not isinstance(plan_id, str) or not plan_id.strip() or len(plan_id) > 128 or "\x00" in plan_id:
                raise ValueError("plan registry returned an invalid plan ID")
            normalized = plan_id.strip()
            if normalized in seen:
                raise ValueError("plan registry returned duplicate plan IDs")
            seen.add(normalized)
            result.append(normalized)
        return tuple(result)

    def run_cycle(self) -> dict:
        """Recover each registered plan once; overlapping cycles are rejected."""
        if self._shutdown.is_set():
            return {"status": "stopped", "processed": 0, "failed": 0}
        if not self._cycle_lock.acquire(blocking=False):
            return {"status": "busy", "processed": 0, "failed": 0}
        processed = failed = 0
        try:
            try:
                plan_ids = self._snapshot_ids(self.list_plan_ids(), self.max_plans_per_cycle)
            except Exception as exc:
                with self._lock:
                    self._failed += 1
                    self._last_error_type = type(exc).__name__
                    self._consecutive_failures += 1
                    exponent = min(self._consecutive_failures - 1, 16)
                    self._next_delay = min(self.max_backoff_seconds, self.poll_interval_seconds * (2 ** exponent))
                self._emit("registry_failed", {"error_type": type(exc).__name__})
                raise
            for plan_id in plan_ids:
                if self._shutdown.is_set():
                    break
                try:
                    self.coordinator.recover_plan(plan_id=plan_id)
                    processed += 1
                except Exception as exc:
                    failed += 1
                    self._emit("plan_recovery_failed", {"plan_id": plan_id, "error_type": type(exc).__name__})
            recovery_decisions = 0
            if not self._shutdown.is_set() and self.process_recovery_decisions is not None:
                try:
                    recovery_decisions = self.process_recovery_decisions(
                        self.max_recovery_decisions_per_cycle
                    )
                    if type(recovery_decisions) is not int or not 0 <= recovery_decisions <= self.max_recovery_decisions_per_cycle:
                        raise ValueError("recovery decision processor returned an invalid count")
                except Exception as exc:
                    failed += 1
                    self._emit("recovery_decision_processing_failed", {
                        "error_type": type(exc).__name__,
                    })
            with self._lock:
                self._cycles += 1
                self._recovered += processed
                self._failed += failed
                self._recovery_decisions_processed += recovery_decisions
                if failed:
                    self._consecutive_failures += 1
                    self._last_error_type = "PlanRecoveryError"
                    exponent = min(self._consecutive_failures - 1, 16)
                    self._next_delay = min(self.max_backoff_seconds, self.poll_interval_seconds * (2 ** exponent))
                else:
                    self._consecutive_failures = 0
                    self._last_error_type = None
                    self._next_delay = self.poll_interval_seconds
            self._emit("cycle_completed", {
                "processed": processed, "failed": failed,
                "recovery_decisions_processed": recovery_decisions,
            })
            return {"status": "degraded" if failed else "completed", "processed": processed, "failed": failed}
        finally:
            self._cycle_lock.release()

    def run_until_shutdown(self) -> None:
        """Run the host-owned polling loop; caller owns thread/process lifecycle."""
        with self._lock:
            if self._started:
                raise RuntimeError("supervisor loop may only be started once")
            self._started = True
        while not self._shutdown.is_set():
            try:
                self.run_cycle()
            except Exception:
                pass
            with self._lock:
                delay = self._next_delay
            self._shutdown.wait(delay)

    def request_shutdown(self) -> None:
        self._shutdown.set()

    def health_snapshot(self) -> TenantDelegationSupervisorSnapshot:
        with self._lock:
            if self._shutdown.is_set():
                state = "stopped"
            elif not self._started:
                state = "not_started"
            elif self._last_error_type is not None:
                state = "degraded"
            else:
                state = "healthy"
            return TenantDelegationSupervisorSnapshot(
                state=state, cycles=self._cycles, recovered_plans=self._recovered,
                failed_plans=self._failed, last_error_type=self._last_error_type,
                consecutive_failures=self._consecutive_failures,
                next_delay_seconds=self._next_delay,
                recovery_decisions_processed=self._recovery_decisions_processed,
            )
