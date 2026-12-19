"""Opt-in async host scheduler for bounded account-erasure service cycles.

The scheduler owns no HTTP surface and accepts only a deployment-composed
AccountErasureSupervisor. It is deliberately inert until start() is called.
"""
from __future__ import annotations

import asyncio
from typing import Any

from core.account_erasure_supervisor import AccountErasureSupervisor


class AccountErasureScheduler:
    """Run finite service cycles until shutdown, without overlapping cycles."""

    def __init__(
        self,
        supervisor: AccountErasureSupervisor,
        *,
        interval_seconds: float = 30.0,
    ) -> None:
        if not isinstance(supervisor, AccountErasureSupervisor):
            raise TypeError("trusted_account_erasure_supervisor_required")
        if (isinstance(interval_seconds, bool)
                or not isinstance(interval_seconds, (int, float))
                or not 1.0 <= float(interval_seconds) <= 3600.0):
            raise ValueError("interval_seconds_must_be_between_1_and_3600")
        self.supervisor = supervisor
        self.interval_seconds = float(interval_seconds)
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._closed = False
        self.cycles_started = 0
        self.cycles_failed = 0
        self.last_report: Any | None = None
        self.last_error_code: str | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        """Start one scheduler task; repeated starts are idempotent."""
        if self._closed:
            raise RuntimeError("account_erasure_scheduler_closed")
        if self.running:
            return
        self._stop.clear()
        self._task = asyncio.create_task(
            self._run(), name="yuki-account-erasure-scheduler",
        )

    async def _run(self) -> None:
        while not self._stop.is_set():
            self.cycles_started += 1
            try:
                self.last_report = await asyncio.to_thread(
                    self.supervisor.run_service_cycle,
                )
                self.last_error_code = None
            except asyncio.CancelledError:
                raise
            except Exception:
                # Never retain provider exceptions, owner IDs, request IDs or
                # adapter payloads in scheduler diagnostics.
                self.cycles_failed += 1
                self.last_error_code = "account_erasure_cycle_failed"
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    async def close(self) -> None:
        """Stop scheduling, wait for an in-flight finite cycle, then close."""
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        task = self._task
        if task is not None:
            await task
        await asyncio.to_thread(self.supervisor.close)
