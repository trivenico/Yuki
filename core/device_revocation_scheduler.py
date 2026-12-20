"""Explicitly started async host scheduler for device revocation recovery.

The embedding ASGI/application host owns this scheduler's lifecycle. Construction
and import are inert; each finite reconciliation cycle runs off the event loop.
"""
from __future__ import annotations

import asyncio

from core.device_revocation_reconciler import DeviceRevocationReconciler


class DeviceRevocationScheduler:
    """Run bounded revocation reconciliation cycles until cooperative shutdown."""

    def __init__(
        self,
        reconciler: DeviceRevocationReconciler,
        *,
        interval_seconds: float = 15.0,
    ) -> None:
        if not isinstance(reconciler, DeviceRevocationReconciler):
            raise TypeError("device_revocation_reconciler_required")
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, (int, float))
            or not 1.0 <= float(interval_seconds) <= 3600.0
        ):
            raise ValueError("interval_seconds_must_be_between_1_and_3600")
        self.reconciler = reconciler
        self.interval_seconds = float(interval_seconds)
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._closed = False
        self.cycles_started = 0
        self.cycles_failed = 0
        self.last_report = None
        self.last_error_code: str | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        """Start one background task; repeated calls are idempotent."""
        if self._closed:
            raise RuntimeError("device_revocation_scheduler_closed")
        if self.running:
            return
        self._stop.clear()
        self._task = asyncio.create_task(
            self._run(), name="yuki-device-revocation-scheduler",
        )

    async def _run(self) -> None:
        while not self._stop.is_set():
            self.cycles_started += 1
            try:
                self.last_report = await asyncio.to_thread(self.reconciler.run_once)
                self.last_error_code = None
            except asyncio.CancelledError:
                raise
            except Exception:
                # Do not retain exception text; it can contain local paths or
                # database details. Pending intents remain durable for retry.
                self.cycles_failed += 1
                self.last_error_code = "device_revocation_cycle_failed"
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    async def close(self) -> None:
        """Stop scheduling and await the current finite cycle before closing."""
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        task = self._task
        if task is not None:
            await task
