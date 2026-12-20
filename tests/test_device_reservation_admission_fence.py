from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService
from core.device_revocation_reconciler import DeviceRevocationReconciler


def _services(tmp_path):
    pairing = DevicePairingService(tmp_path / "pairing.sqlite3")
    challenge = pairing.create_pairing_challenge("owner-1")
    device = pairing.pair_device(challenge.code, "worker").device
    reservations = DeviceResourceReservationService(
        tmp_path / "reservations.sqlite3",
        pairing_service=pairing,
    )
    return pairing, device, reservations


def test_bound_reservation_service_admits_active_device(tmp_path):
    pairing, device, reservations = _services(tmp_path)

    generation = reservations.publish_capacity(
        "owner-1", device.device_id,
        memory_bytes=4096, cpu_millicores=2000,
    )
    lease = reservations.reserve(
        "owner-1", device.device_id, "task-1",
        memory_bytes=512, cpu_millicores=250,
        idempotency_key="task-1",
    )

    assert generation == 1
    assert lease.status == "active"
    assert pairing.owns_active_device("owner-1", device.device_id)


def test_reservation_admission_fails_closed_after_revocation(tmp_path):
    pairing, device, reservations = _services(tmp_path)
    reservations.publish_capacity(
        "owner-1", device.device_id,
        memory_bytes=4096, cpu_millicores=2000,
    )
    assert pairing.revoke_device("owner-1", device.device_id)

    with pytest.raises(PermissionError, match="device_not_owned_or_paired"):
        reservations.reserve(
            "owner-1", device.device_id, "task-2",
            memory_bytes=256, cpu_millicores=100,
            idempotency_key="task-2",
        )


def test_capacity_publication_fails_closed_during_pending_revocation(tmp_path):
    pairing, device, reservations = _services(tmp_path)
    assert pairing.revoke_device("owner-1", device.device_id)

    with pytest.raises(PermissionError, match="device_not_owned_or_paired"):
        reservations.publish_capacity(
            "owner-1", device.device_id,
            memory_bytes=4096, cpu_millicores=2000,
        )


def test_reservation_authority_cannot_be_rebound_to_another_pairing_service(tmp_path):
    pairing, device, reservations = _services(tmp_path)
    other = DevicePairingService(tmp_path / "other-pairing.sqlite3")

    with pytest.raises(ValueError, match="reservation_pairing_service_already_bound"):
        reservations.bind_pairing_service(other)

    assert reservations.pairing_service is pairing



def test_concurrent_revocation_waits_for_inflight_admission_then_reconciles(tmp_path, monkeypatch):
    pairing, device, reservations = _services(tmp_path)
    reservations.publish_capacity(
        "owner-1", device.device_id,
        memory_bytes=4096, cpu_millicores=2000,
    )
    admission_entered = Event()
    allow_admission = Event()
    revocation_started = Event()
    original_reserve = reservations._reserve_unfenced
    original_revoke = pairing.revoke_device

    def paused_reserve(*args, **kwargs):
        admission_entered.set()
        if not allow_admission.wait(timeout=5):
            raise TimeoutError("test_admission_release_timeout")
        return original_reserve(*args, **kwargs)

    def tracked_revoke(*args, **kwargs):
        revocation_started.set()
        return original_revoke(*args, **kwargs)

    monkeypatch.setattr(reservations, "_reserve_unfenced", paused_reserve)
    monkeypatch.setattr(pairing, "revoke_device", tracked_revoke)

    with ThreadPoolExecutor(max_workers=2) as pool:
        admission = pool.submit(
            reservations.reserve,
            "owner-1", device.device_id, "task-race",
            memory_bytes=512, cpu_millicores=250,
            idempotency_key="task-race",
        )
        assert admission_entered.wait(timeout=5)
        revocation = pool.submit(pairing.revoke_device, "owner-1", device.device_id)
        assert revocation_started.wait(timeout=5)
        assert not revocation.done(), "revocation must wait behind the admission write fence"
        allow_admission.set()
        lease = admission.result(timeout=5)
        assert revocation.result(timeout=5) is True

    report = DeviceRevocationReconciler(pairing, reservations).run_once()
    assert (report.attempted, report.completed, report.failed) == (1, 1, 0)
    stored = reservations.get_reservation_by_id("owner-1", lease.reservation_id)
    assert stored["status"] == "released"
