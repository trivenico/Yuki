from __future__ import annotations

import pytest

from core.device_pairing import DevicePairingService
from core.device_resource_reservations import (
    DeviceResourceReservationService,
    StaleCapacitySequence,
)


def _services(tmp_path):
    pairing = DevicePairingService(tmp_path / "pairing.sqlite3")
    challenge = pairing.create_pairing_challenge("owner-1")
    credential = pairing.pair_device(challenge.code, "agent")
    ledger_path = tmp_path / "reservations.sqlite3"
    ledger = DeviceResourceReservationService(ledger_path, pairing_service=pairing)
    return pairing, credential, ledger_path, ledger


def _publish(ledger, token, sequence, memory):
    return ledger.publish_authenticated_capacity(
        token, sequence=sequence, memory_bytes=memory,
        cpu_millicores=2000, gpu_memory_bytes=0,
    )


def test_capacity_sequence_is_monotonic_and_replay_is_rejected(tmp_path):
    pairing, credential, _, ledger = _services(tmp_path)

    assert _publish(ledger, credential.token, 1, 4096) == 1
    assert ledger.capacity_sequence("owner-1", credential.device.device_id) == 1
    assert _publish(ledger, credential.token, 2, 8192) == 2
    assert ledger.capacity_sequence("owner-1", credential.device.device_id) == 2

    with pytest.raises(StaleCapacitySequence, match="capacity_sequence_replayed_or_stale"):
        _publish(ledger, credential.token, 2, 16384)
    with pytest.raises(StaleCapacitySequence, match="capacity_sequence_replayed_or_stale"):
        _publish(ledger, credential.token, 1, 16384)

    assert ledger.capacity_sequence("owner-1", credential.device.device_id) == 2


def test_capacity_sequence_watermark_survives_service_restart(tmp_path):
    pairing, credential, ledger_path, ledger = _services(tmp_path)
    assert _publish(ledger, credential.token, 9, 4096) == 1

    restarted = DeviceResourceReservationService(
        ledger_path, pairing_service=pairing,
    )
    assert restarted.capacity_sequence("owner-1", credential.device.device_id) == 9
    with pytest.raises(StaleCapacitySequence):
        _publish(restarted, credential.token, 8, 8192)
    assert _publish(restarted, credential.token, 10, 8192) == 2


def test_capacity_sequence_requires_authenticated_active_device(tmp_path):
    pairing, credential, _, ledger = _services(tmp_path)

    with pytest.raises(PermissionError, match="device_not_owned_or_paired"):
        _publish(ledger, "invalid-token", 1, 4096)
    assert ledger.capacity_sequence("owner-1", credential.device.device_id) is None

    assert pairing.revoke_device("owner-1", credential.device.device_id)
    with pytest.raises(PermissionError, match="device_not_owned_or_paired"):
        _publish(ledger, credential.token, 2, 4096)
    assert ledger.capacity_sequence("owner-1", credential.device.device_id) is None


def test_invalid_capacity_does_not_advance_sequence_watermark(tmp_path):
    _, credential, _, ledger = _services(tmp_path)

    with pytest.raises(ValueError, match="invalid_memory_bytes"):
        ledger.publish_authenticated_capacity(
            credential.token, sequence=3, memory_bytes=-1,
            cpu_millicores=100,
        )
    assert ledger.capacity_sequence("owner-1", credential.device.device_id) is None
    assert _publish(ledger, credential.token, 3, 4096) == 1
