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


def test_ed25519_device_authentication_is_single_use_and_revocable(tmp_path):
    serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
    ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
    service = DevicePairingService(tmp_path / "devices.sqlite3")
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pairing = service.create_pairing_challenge("owner-one")
    credential = service.pair_device(pairing.code, "Windows PC", public_key=public_key)
    assert credential.token == ""
    assert service.authenticate_device(credential.token) is None

    challenge = service.create_device_auth_challenge(credential.device.device_id)
    signature = private_key.sign(challenge.message)
    authenticated = service.authenticate_device_signature(
        credential.device.device_id, challenge.challenge_id, signature
    )
    assert authenticated.owner_id == "owner-one"
    with pytest.raises(DevicePairingError):
        service.authenticate_device_signature(
            credential.device.device_id, challenge.challenge_id, signature
        )

    second = service.create_device_auth_challenge(credential.device.device_id)
    assert service.revoke_device("owner-one", credential.device.device_id) is True
    with pytest.raises(DevicePairingError):
        service.authenticate_device_signature(
            credential.device.device_id, second.challenge_id, private_key.sign(second.message)
        )


def test_ed25519_device_auth_rejects_wrong_key_and_bad_signature(tmp_path):
    serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
    ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
    service = DevicePairingService(tmp_path / "devices.sqlite3")
    private_key = ed25519.Ed25519PrivateKey.generate()
    wrong_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pairing = service.create_pairing_challenge("owner-one")
    device = service.pair_device(pairing.code, "OCI", public_key=public_key).device
    challenge = service.create_device_auth_challenge(device.device_id)
    with pytest.raises(DevicePairingError):
        service.authenticate_device_signature(
            device.device_id, challenge.challenge_id, wrong_key.sign(challenge.message)
        )
    # Invalid proofs do not consume a valid challenge, allowing the device to retry.
    assert service.authenticate_device_signature(
        device.device_id, challenge.challenge_id, private_key.sign(challenge.message)
    ).device_id == device.device_id


def test_ed25519_challenge_issuance_is_rate_limited_per_device(tmp_path):
    from core.device_pairing import DevicePairingRateLimitError

    serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
    ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
    service = DevicePairingService(tmp_path / "devices.sqlite3")
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pairing = service.create_pairing_challenge("owner-one")
    device = service.pair_device(pairing.code, "Windows PC", public_key=public_key).device

    for _ in range(20):
        service.create_device_auth_challenge(device.device_id)
    with pytest.raises(DevicePairingRateLimitError):
        service.create_device_auth_challenge(device.device_id)



def test_owner_pairing_challenge_issuance_is_rate_limited(tmp_path):
    from core.device_pairing import DevicePairingRateLimitError

    service = DevicePairingService(tmp_path / "devices.sqlite3")
    for _ in range(10):
        service.create_pairing_challenge("owner-one")
    with pytest.raises(DevicePairingRateLimitError):
        service.create_pairing_challenge("owner-one")

    # The limit is owner-scoped; it must not block another owner.
    other = service.create_pairing_challenge("owner-two")
    assert other.code
