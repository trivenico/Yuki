from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core.device_revocation_scheduler import DeviceRevocationScheduler


class FakeReconciler:
    def __init__(self):
        self.calls = 0
        self.fail = False

    def run_once(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("sensitive_database_detail")
        return SimpleNamespace(attempted=1, completed=1, failed=0)


def test_scheduler_is_inert_until_explicit_start():
    reconciler = FakeReconciler()
    scheduler = DeviceRevocationScheduler(reconciler)
    assert reconciler.calls == 0
    assert scheduler.cycles_started == 0
    assert not scheduler.running


def test_scheduler_runs_and_stops_cleanly():
    async def scenario():
        reconciler = FakeReconciler()
        scheduler = DeviceRevocationScheduler(
            reconciler, interval_seconds=3600,
        )
        await scheduler.start()
        await scheduler.start()
        for _ in range(100):
            if reconciler.calls and scheduler.last_report is not None:
                break
            await asyncio.sleep(0.005)
        assert reconciler.calls == 1
        assert scheduler.running
        assert scheduler.last_report is not None
        assert scheduler.last_report.completed == 1
        await scheduler.close()
        assert not scheduler.running
        with pytest.raises(RuntimeError, match="device_revocation_scheduler_closed"):
            await scheduler.start()
        await scheduler.close()

    asyncio.run(scenario())


def test_scheduler_sanitizes_cycle_failure_and_continues():
    async def scenario():
        reconciler = FakeReconciler()
        reconciler.fail = True
        scheduler = DeviceRevocationScheduler(
            reconciler, interval_seconds=1,
        )
        await scheduler.start()
        for _ in range(100):
            if scheduler.cycles_failed:
                break
            await asyncio.sleep(0.005)
        assert scheduler.cycles_failed == 1
        assert scheduler.last_error_code == "device_revocation_cycle_failed"
        await scheduler.close()

    asyncio.run(scenario())


def test_scheduler_rejects_invalid_configuration():
    with pytest.raises(TypeError, match="device_revocation_reconciler_required"):
        DeviceRevocationScheduler(object())
    with pytest.raises(ValueError, match="interval_seconds_must_be_between_1_and_3600"):
        DeviceRevocationScheduler(FakeReconciler(), interval_seconds=0)
