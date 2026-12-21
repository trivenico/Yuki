"""Host-owned periodic recovery for inference reservation sagas.

Construction/import are inert. The ASGI host owns startup and shutdown. Each
cycle is bounded and runs off the event loop; exceptions are sanitized while
durable intents remain available for a later retry.
"""
from __future__ import annotations

import asyncio

from core.inference_jobs import InferenceJobService


class InferenceReservationRecoveryScheduler:
    """Reconcile reserve-before-bind and terminal-release journals."""

    def __init__(
        self,
        jobs: InferenceJobService,
        *,
        interval_seconds: float = 15.0,
        batch_size: int = 100,
    ) -> None:
        if not isinstance(jobs, InferenceJobService):
            raise TypeError("inference_job_service_required")
        if jobs.reservation_service is None:
            raise ValueError("reservation_service_required")
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, (int, float))
            or not 1.0 <= float(interval_seconds) <= 3600.0
        ):
            raise ValueError("interval_seconds_must_be_between_1_and_3600")
        if type(batch_size) is not int or not 1 <= batch_size <= 1000:
            raise ValueError("batch_size_must_be_between_1_and_1000")
        self.jobs = jobs
        self.interval_seconds = float(interval_seconds)
        self.batch_size = batch_size
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._closed = False
        self.cycles_started = 0
        self.cycles_failed = 0
        self.last_report: dict[str, int] | None = None
        self.last_error_code: str | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def run_once(self) -> dict[str, int]:
        """Run one bounded, idempotent reconciliation pass."""
        intents = self.jobs.reconcile_pending_reservation_intents(
            limit=self.batch_size,
        )
        operations = self.jobs.reconcile_pending_reservation_operations(
            limit=self.batch_size,
        )
        return {
            "reservation_intents_reconciled": int(intents),
            "reservation_operations_reconciled": int(operations),
        }

    async def start(self) -> None:
        if self._closed:
            raise RuntimeError("inference_reservation_scheduler_closed")
        if self.running:
            return
        self._stop.clear()
        self._task = asyncio.create_task(
            self._run(), name="yuki-inference-reservation-recovery",
        )

    async def _run(self) -> None:
        while not self._stop.is_set():
            self.cycles_started += 1
            try:
                self.last_report = await asyncio.to_thread(self.run_once)
                self.last_error_code = None
            except asyncio.CancelledError:
                raise
            except Exception:
                self.cycles_failed += 1
                self.last_error_code = "inference_reservation_reconciliation_failed"
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        if self._task is not None:
            await self._task
