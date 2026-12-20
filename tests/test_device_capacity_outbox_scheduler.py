from __future__ import annotations

import asyncio

from core.device_agent import DeviceAgentService
from core.device_capacity_outbox_scheduler import DeviceCapacityOutboxScheduler
from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService


def _services(tmp_path):
    pairing = DevicePairingService(tmp_path / "pairing.sqlite3")
    challenge = pairing.create_pairing_challenge("owner-1")
    credential = pairing.pair_device(challenge.code, "agent")
    ledger_path = tmp_path / "reservations.sqlite3"
    ledger = DeviceResourceReservationService(ledger_path, pairing_service=pairing)
    agent_path = tmp_path / "agent.sqlite3"
    agent = DeviceAgentService(agent_path, pairing, reservation_service=ledger)
    return pairing, credential, ledger, agent


def _capabilities():
    return {
        "cpu_millicores": 4000,
        "ram_total_bytes": 16384,
        "ram_available_bytes": 8192,
        "gpus": [{"memory_total_bytes": 4096, "memory_available_bytes": 2048}],
    }


def test_reconcile_pending_capacity_recovers_outbox_after_restart(tmp_path, monkeypatch):
    pairing, credential, ledger, agent = _services(tmp_path)
    original = ledger._publish_sequenced_capacity_unfenced

    def unavailable(*args, **kwargs):
        raise OSError("private database detail")

    monkeypatch.setattr(ledger, "_publish_sequenced_capacity_unfenced", unavailable)
    agent.heartbeat(
        credential.token, sequence=3, status="idle", capabilities=_capabilities(),
    )
    monkeypatch.setattr(ledger, "_publish_sequenced_capacity_unfenced", original)

    restarted = DeviceAgentService(
        tmp_path / "agent.sqlite3", pairing,
        reservation_service=DeviceResourceReservationService(
            tmp_path / "reservations.sqlite3", pairing_service=pairing,
        ),
    )
    report = restarted.reconcile_pending_capacity(limit=10)
    assert report == {"scanned": 1, "published": 1, "skipped": 0, "failed": 0}
    assert restarted.reservation_service.capacity_sequence(
        "owner-1", credential.device.device_id,
    ) == 3
    assert restarted.reconcile_pending_capacity(limit=10)["scanned"] == 0


def test_reconcile_skips_and_discards_revoked_device_outbox(tmp_path, monkeypatch):
    pairing, credential, ledger, agent = _services(tmp_path)

    def unavailable(*args, **kwargs):
        raise OSError("ledger unavailable")

    monkeypatch.setattr(ledger, "_publish_sequenced_capacity_unfenced", unavailable)
    agent.heartbeat(
        credential.token, sequence=1, status="idle", capabilities=_capabilities(),
    )
    pairing.revoke_device("owner-1", credential.device.device_id)
    report = agent.reconcile_pending_capacity(limit=10)
    assert report == {"scanned": 1, "published": 0, "skipped": 1, "failed": 0}
    assert agent.reconcile_pending_capacity(limit=10)["scanned"] == 0


def test_capacity_scheduler_starts_once_and_drains_cycle_on_close(tmp_path):
    _, _, _, agent = _services(tmp_path)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def exercise():
        def run_once():
            # The scheduler runs synchronous service work in a worker thread.
            entered_loop = asyncio.run_coroutine_threadsafe(entered.set(), loop)
            entered_loop.result(timeout=2)
            asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=2)
            return {"published": 1}

        agent.run_once = run_once
        scheduler = DeviceCapacityOutboxScheduler(agent, interval_seconds=60)
        await scheduler.start()
        await scheduler.start()
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert scheduler.cycles_started == 1
        closing = asyncio.create_task(scheduler.close())
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        await asyncio.wait_for(closing, timeout=2)
        assert scheduler.last_report == {"published": 1}
        assert not scheduler.running

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(exercise())
    finally:
        loop.close()


def test_capacity_scheduler_sanitizes_cycle_errors(tmp_path):
    _, _, _, agent = _services(tmp_path)
    agent.run_once = lambda: (_ for _ in ()).throw(RuntimeError("secret path and SQL"))

    async def exercise():
        scheduler = DeviceCapacityOutboxScheduler(agent, interval_seconds=60)
        await scheduler.start()
        for _ in range(100):
            if scheduler.cycles_failed:
                break
            await asyncio.sleep(0.01)
        await scheduler.close()
        assert scheduler.cycles_failed == 1
        assert scheduler.last_error_code == "device_capacity_reconciliation_failed"
        assert "secret" not in repr(scheduler.last_error_code)

    asyncio.run(exercise())
