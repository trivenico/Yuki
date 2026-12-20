from __future__ import annotations

import pytest

from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService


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
