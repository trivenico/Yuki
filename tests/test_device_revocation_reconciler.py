from __future__ import annotations

import pytest

from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService
from core.device_revocation_reconciler import DeviceRevocationReconciler


def _services(tmp_path):
    pairing = DevicePairingService(tmp_path / "pairing.sqlite3")
    reservations = DeviceResourceReservationService(tmp_path / "reservations.sqlite3")
    return pairing, reservations


def _paired(pairing, owner="owner-1"):
    challenge = pairing.create_pairing_challenge(owner)
    return pairing.pair_device(challenge.code, "worker").device.device_id


def test_reconciler_releases_reservations_and_completes_pending_intent(tmp_path):
    pairing, reservations = _services(tmp_path)
    device_id = _paired(pairing)
    reservations.publish_capacity(
        "owner-1", device_id, memory_bytes=2048, cpu_millicores=1000,
    )
    lease = reservations.reserve(
        "owner-1", device_id, "task-1", memory_bytes=256,
        cpu_millicores=100, idempotency_key="task-1",
    )
    assert pairing.revoke_device("owner-1", device_id)

    report = DeviceRevocationReconciler(pairing, reservations).run_once()

    assert (report.attempted, report.completed, report.failed) == (1, 1, 0)
    assert pairing.pending_device_revocations() == []
    assert reservations.get_reservation_by_id(
        "owner-1", lease.reservation_id,
    )["status"] == "released"


def test_reconciler_keeps_failed_intent_and_continues_other_devices(tmp_path, monkeypatch):
    pairing, reservations = _services(tmp_path)
    first = _paired(pairing, "owner-1")
    second = _paired(pairing, "owner-2")
    assert pairing.revoke_device("owner-1", first)
    assert pairing.revoke_device("owner-2", second)
    original = reservations.revoke_device_reservations

    def fail_first(owner_id, device_id):
        if device_id == first:
            raise RuntimeError("temporary_ledger_failure")
        return original(owner_id, device_id)

    monkeypatch.setattr(reservations, "revoke_device_reservations", fail_first)
    report = DeviceRevocationReconciler(pairing, reservations).run_once()

    assert report.attempted == 2
    assert report.completed == 1
    assert report.failed == 1
    assert [item["device_id"] for item in pairing.pending_device_revocations()] == [first]

    monkeypatch.setattr(reservations, "revoke_device_reservations", original)
    retry = DeviceRevocationReconciler(pairing, reservations).run_once()
    assert (retry.attempted, retry.completed, retry.failed) == (1, 1, 0)
    assert pairing.pending_device_revocations() == []


def test_reconciler_batch_size_is_bounded(tmp_path):
    pairing, reservations = _services(tmp_path)
    with pytest.raises(ValueError, match="batch_size_must_be_between_1_and_500"):
        DeviceRevocationReconciler(pairing, reservations, batch_size=501)
