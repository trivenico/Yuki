"""Explicitly started scheduler for durable device capacity outbox recovery.

Construction/import are inert. The embedding ASGI host owns startup and shutdown.
Each finite reconciliation cycle runs off the event loop and retains retryable
outbox rows on transient failure.
"""
from __future__ import annotations

import asyncio

from core.device_agent import DeviceAgentService


class DeviceCapacityOutboxScheduler:
    """Run bounded capacity-outbox reconciliation until cooperative shutdown."""

    def __init__(self, agent: DeviceAgentService, *, interval_seconds: float = 15.0):
        if not isinstance(agent, DeviceAgentService):
            raise TypeError("device_agent_service_required")
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, (int, float))
            or not 1.0 <= float(interval_seconds) <= 3600.0
        ):
            raise ValueError("interval_seconds_must_be_between_1_and_3600")
        self.agent = agent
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
        if self._closed:
            raise RuntimeError("device_capacity_scheduler_closed")
        if self.running:
            return
        self._stop.clear()
        self._task = asyncio.create_task(
            self._run(), name="yuki-device-capacity-outbox-scheduler",
        )

    async def _run(self) -> None:
        while not self._stop.is_set():
            self.cycles_started += 1
            try:
                self.last_report = await asyncio.to_thread(self.agent.run_once)
                self.last_error_code = None
            except asyncio.CancelledError:
                raise
            except Exception:
                self.cycles_failed += 1
                self.last_error_code = "device_capacity_reconciliation_failed"
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                continue

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        if self._task is not None:
            await self._task
