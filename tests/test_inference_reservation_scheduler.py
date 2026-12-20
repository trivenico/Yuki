from __future__ import annotations

import asyncio
from threading import Event

import pytest

from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService
from core.inference_jobs import InferenceJobService
from core.inference_reservation_scheduler import InferenceReservationRecoveryScheduler


def _jobs(tmp_path):
    pairing = DevicePairingService(tmp_path / "pairing.sqlite3")
    reservations = DeviceResourceReservationService(
        tmp_path / "reservations.sqlite3", pairing_service=pairing,
    )
    return InferenceJobService(
        tmp_path / "jobs.sqlite3", pairing, reservation_service=reservations,
    )


def test_run_once_reconciles_both_bounded_journals(tmp_path, monkeypatch):
    jobs = _jobs(tmp_path)
    calls = []
    monkeypatch.setattr(
        jobs, "reconcile_pending_reservation_intents",
        lambda *, limit: calls.append(("intents", limit)) or 3,
    )
    monkeypatch.setattr(
        jobs, "reconcile_pending_reservation_operations",
        lambda *, limit: calls.append(("operations", limit)) or 2,
    )
    scheduler = InferenceReservationRecoveryScheduler(jobs, batch_size=7)
    assert scheduler.run_once() == {
        "reservation_intents_reconciled": 3,
        "reservation_operations_reconciled": 2,
    }
    assert calls == [("intents", 7), ("operations", 7)]


def test_scheduler_starts_once_and_waits_for_active_cycle_on_close(tmp_path):
    jobs = _jobs(tmp_path)
    entered = Event()
    release = Event()

    def run_once():
        entered.set()
        if not release.wait(timeout=2):
            raise TimeoutError("test_release_timeout")
        return {"reservation_intents_reconciled": 1,
                "reservation_operations_reconciled": 1}

    scheduler = InferenceReservationRecoveryScheduler(jobs, interval_seconds=60)
    scheduler.run_once = run_once

    async def exercise():
        await scheduler.start()
        await scheduler.start()
        assert await asyncio.to_thread(entered.wait, 2)
        assert scheduler.cycles_started == 1
        closing = asyncio.create_task(scheduler.close())
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        await asyncio.wait_for(closing, timeout=2)
        assert scheduler.last_report["reservation_intents_reconciled"] == 1
        assert not scheduler.running
        with pytest.raises(RuntimeError, match="scheduler_closed"):
            await scheduler.start()

    asyncio.run(exercise())


def test_scheduler_sanitizes_reconciliation_errors(tmp_path):
    jobs = _jobs(tmp_path)
    scheduler = InferenceReservationRecoveryScheduler(jobs)
    scheduler.run_once = lambda: (_ for _ in ()).throw(
        RuntimeError("private SQL path and credentials"),
    )

    async def exercise():
        await scheduler.start()
        for _ in range(100):
            if scheduler.cycles_failed:
                break
            await asyncio.sleep(0.01)
        await scheduler.close()
        assert scheduler.cycles_failed == 1
        assert scheduler.last_error_code == "inference_reservation_reconciliation_failed"
        assert "credentials" not in repr(scheduler.last_error_code)

    asyncio.run(exercise())


@pytest.mark.parametrize("kwargs", [
    {"interval_seconds": 0},
    {"interval_seconds": True},
    {"batch_size": 0},
    {"batch_size": 1001},
])
def test_scheduler_rejects_unbounded_configuration(tmp_path, kwargs):
    with pytest.raises(ValueError):
        InferenceReservationRecoveryScheduler(_jobs(tmp_path), **kwargs)
