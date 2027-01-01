from __future__ import annotations

import pytest

from core.device_pairing import DevicePairingError, DevicePairingService, PairingRateLimited


def test_pairing_challenge_creation_is_rate_limited_per_owner(tmp_path):
    service = DevicePairingService(tmp_path / "pairing.sqlite3")
    for _ in range(10):
        service.create_pairing_challenge("owner-1")

    service = DevicePairingService(tmp_path / "pairing.sqlite3")
    with pytest.raises(PairingRateLimited):
        service.create_pairing_challenge("owner-1")

    # A separate owner has an independent quota.
    assert service.create_pairing_challenge("owner-2").code


def test_invalid_pairing_attempts_are_rate_limited_per_source(tmp_path):
    service = DevicePairingService(tmp_path / "pairing.sqlite3")

    for _ in range(20):
        with pytest.raises(DevicePairingError):
            service.pair_device("invalid-code", "worker", rate_limit_key="192.0.2.10")

    service = DevicePairingService(tmp_path / "pairing.sqlite3")
    with pytest.raises(PairingRateLimited):
        service.pair_device("invalid-code", "worker", rate_limit_key="192.0.2.10")

    # A different source is not blocked by the first source's attempts.
    challenge = service.create_pairing_challenge("owner-1")
    credential = service.pair_device(
        challenge.code, "worker", rate_limit_key="192.0.2.11"
    )
    assert credential.device.owner_id == "owner-1"


@pytest.mark.parametrize("code", ["x" * 19, "x" * 129, "x" * 31 + "/", "é" * 32])
def test_invalid_pairing_codes_fail_closed_before_ascii_hashing(tmp_path, code):
    service = DevicePairingService(tmp_path / "pairing.sqlite3")

    with pytest.raises(DevicePairingError):
        service.pair_device(code, "worker", rate_limit_key="192.0.2.20")


def test_rate_limit_subject_hash_uses_unambiguous_nul_separator(tmp_path):
    import hashlib
    from unittest.mock import patch

    service = DevicePairingService(tmp_path / "pairing.sqlite3")
    with patch("core.device_pairing.hashlib.sha256", wraps=hashlib.sha256) as digest:
        service.create_pairing_challenge("owner-1")

    assert digest.call_args_list[0].args[0] == b"challenge\x00owner-1"


def test_rate_limit_subject_capacity_fails_closed_without_eviction(tmp_path, monkeypatch):
    import core.device_pairing as pairing

    monkeypatch.setattr(pairing, "_MAX_RATE_LIMIT_SUBJECTS_PER_ACTION", 1)
    service = DevicePairingService(tmp_path / "pairing.sqlite3")
    service.create_pairing_challenge("owner-1")

    with pytest.raises(PairingRateLimited):
        service.create_pairing_challenge("owner-2")

    # Existing subjects retain their own quota even when the table is full.
    # Consume the remaining nine attempts, then verify the original quota is
    # still enforced rather than having been reset by capacity handling.
    for _ in range(9):
        assert service.create_pairing_challenge("owner-1").code

    with pytest.raises(PairingRateLimited):
        service.create_pairing_challenge("owner-1")


@pytest.mark.parametrize("owner_id", ["owner-" + chr(0xD800), "é" * 65])
def test_pairing_challenge_rejects_unencodable_or_oversized_owner_before_sqlite(tmp_path, owner_id):
    service = DevicePairingService(tmp_path / "pairing.sqlite3")
    with pytest.raises(ValueError):
        service.create_pairing_challenge(owner_id)
    with service._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM device_pairing_challenges").fetchone()[0] == 0


def test_pairing_rejects_unencodable_device_name_and_rate_limit_subject(tmp_path):
    service = DevicePairingService(tmp_path / "pairing.sqlite3")
    challenge = service.create_pairing_challenge("owner-1")
    with pytest.raises(ValueError):
        service.pair_device(challenge.code, "worker-" + chr(0xD800))
    with pytest.raises(ValueError, match="invalid_pairing_rate_limit_subject"):
        service.pair_device(challenge.code, "worker", rate_limit_key="source-" + chr(0xD800))
    # Validation failures must not consume the one-time pairing challenge.
    credential = service.pair_device(challenge.code, "worker", rate_limit_key="192.0.2.30")
    assert credential.device.owner_id == "owner-1"
