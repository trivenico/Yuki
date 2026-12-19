"""Tests for opt-in bounded account-erasure scheduling."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import Mock

from core.account_erasure_scheduler import AccountErasureScheduler
from core.account_erasure_supervisor import AccountErasureSupervisor


class AccountErasureSchedulerTests(unittest.IsolatedAsyncioTestCase):
    def _supervisor(self):
        supervisor = Mock(spec=AccountErasureSupervisor)
        supervisor.run_service_cycle.return_value = object()
        return supervisor

    async def test_scheduler_is_inert_until_explicitly_started(self):
        supervisor = self._supervisor()
        scheduler = AccountErasureScheduler(supervisor)
        await asyncio.sleep(0)
        supervisor.run_service_cycle.assert_not_called()
        self.assertFalse(scheduler.running)
        await scheduler.close()
        supervisor.close.assert_called_once_with()

    async def test_start_is_idempotent_and_close_stops_future_cycles(self):
        supervisor = self._supervisor()
        scheduler = AccountErasureScheduler(supervisor, interval_seconds=3600)
        await scheduler.start()
        await scheduler.start()
        for _ in range(20):
            if supervisor.run_service_cycle.called:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(supervisor.run_service_cycle.call_count, 1)
        self.assertTrue(scheduler.running)
        await scheduler.close()
        self.assertFalse(scheduler.running)
        supervisor.close.assert_called_once_with()
        calls = supervisor.run_service_cycle.call_count
        await asyncio.sleep(0)
        self.assertEqual(supervisor.run_service_cycle.call_count, calls)

    async def test_cycle_failure_is_sanitized_and_scheduler_continues(self):
        supervisor = self._supervisor()
        supervisor.run_service_cycle.side_effect = RuntimeError("secret owner and provider data")
        scheduler = AccountErasureScheduler(supervisor, interval_seconds=3600)
        await scheduler.start()
        for _ in range(20):
            if scheduler.cycles_failed:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(scheduler.cycles_failed, 1)
        self.assertEqual(scheduler.last_error_code, "account_erasure_cycle_failed")
        self.assertNotIn("secret", str(scheduler.last_error_code))
        await scheduler.close()

    async def test_close_waits_for_in_flight_cycle(self):
        entered = threading_event = asyncio.Event()
        release = asyncio.Event()
        supervisor = self._supervisor()

        def blocking_cycle():
            entered_loop = asyncio.run_coroutine_threadsafe(entered.set(), loop)
            entered_loop.result(timeout=2)
            asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=2)

        loop = asyncio.get_running_loop()
        supervisor.run_service_cycle.side_effect = blocking_cycle
        scheduler = AccountErasureScheduler(supervisor, interval_seconds=3600)
        await scheduler.start()
        await asyncio.wait_for(entered.wait(), timeout=2)
        closing = asyncio.create_task(scheduler.close())
        await asyncio.sleep(0)
        self.assertFalse(closing.done())
        release.set()
        await asyncio.wait_for(closing, timeout=2)
        supervisor.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
