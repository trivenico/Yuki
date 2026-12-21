from __future__ import annotations

import pytest

from core.device_pairing import DevicePairingService


def _paired(tmp_path):
    pairing = DevicePairingService(tmp_path / "pairing.sqlite3")
    challenge = pairing.create_pairing_challenge("owner-1")
    credential = pairing.pair_device(challenge.code, "agent")
    return pairing, credential


def test_authenticated_device_callback_runs_with_device_identity(tmp_path):
    pairing, credential = _paired(tmp_path)

    result = pairing.with_authenticated_device(
        credential.token,
        lambda device: (device.owner_id, device.device_id),
    )

    assert result == ("owner-1", credential.device.device_id)


def test_authenticated_device_callback_is_not_invoked_for_invalid_or_revoked_token(tmp_path):
    pairing, credential = _paired(tmp_path)
    invoked = []

    assert pairing.with_authenticated_device("invalid-token", lambda device: invoked.append(device)) is None
    assert invoked == []

    assert pairing.revoke_device("owner-1", credential.device.device_id)
    assert pairing.with_authenticated_device(credential.token, lambda device: invoked.append(device)) is None
    assert invoked == []


def test_active_device_snapshot_excludes_pending_revocation(tmp_path):
    pairing, credential = _paired(tmp_path)
    device_id = credential.device.device_id

    active = pairing.with_active_device_ids("owner-1", lambda ids: ids)
    assert device_id in active
    assert pairing.is_device_revocation_pending("owner-1", device_id) is False

    assert pairing.revoke_device("owner-1", device_id)
    assert pairing.is_device_revocation_pending("owner-1", device_id) is True
    active_after_revoke = pairing.with_active_device_ids("owner-1", lambda ids: ids)
    assert device_id not in active_after_revoke


def test_pairing_callbacks_validate_callable(tmp_path):
    pairing, credential = _paired(tmp_path)

    with pytest.raises(TypeError, match="operation_must_be_callable"):
        pairing.with_authenticated_device(credential.token, None)

    with pytest.raises(TypeError, match="operation_must_be_callable"):
        pairing.with_active_device_ids("owner-1", None)
