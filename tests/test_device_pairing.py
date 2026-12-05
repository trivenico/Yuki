from __future__ import annotations

import pytest

from core.device_pairing import DevicePairingError, DevicePairingService


def test_pairing_code_rejects_non_ascii_without_leaking_encoding_error(tmp_path):
    service = DevicePairingService(tmp_path / "devices.sqlite3")
    with pytest.raises(DevicePairingError, match="Invalid or expired pairing challenge"):
        service.pair_device("é" * 24, "Windows PC")


def test_revocation_invalidates_device_credential_and_is_owner_scoped(tmp_path):
    service = DevicePairingService(tmp_path / "devices.sqlite3")
    challenge = service.create_pairing_challenge("owner-one")
    credential = service.pair_device(challenge.code, "Windows PC")

    assert service.authenticate_device(credential.token).device_id == credential.device.device_id
    assert service.revoke_device("owner-two", credential.device.device_id) is False
    assert service.authenticate_device(credential.token) is not None

    assert service.revoke_device("owner-one", credential.device.device_id) is True
    assert service.authenticate_device(credential.token) is None
    assert service.revoke_device("owner-one", credential.device.device_id) is False


def test_pairing_challenge_is_single_use(tmp_path):
    service = DevicePairingService(tmp_path / "devices.sqlite3")
    challenge = service.create_pairing_challenge("owner-one")
    first = service.pair_device(challenge.code, "Windows PC")
    assert first.device.owner_id == "owner-one"
    with pytest.raises(DevicePairingError):
        service.pair_device(challenge.code, "OCI")
