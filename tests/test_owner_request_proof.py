from __future__ import annotations

import hashlib

import pytest

crypto_serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")

from core.owner_device_authorization import (
    OwnerDeviceAuthorizationError,
    OwnerDeviceAuthorizationStore,
    owner_authorization_proof_bytes,
)


def create_grant(tmp_path):
    from datetime import datetime, timezone
    clock_value = [datetime(2026, 12, 5, tzinfo=timezone.utc)]
    store = OwnerDeviceAuthorizationStore(
        tmp_path / "owner-grants.sqlite3", clock=lambda: clock_value[0])
    private = ed25519.Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=crypto_serialization.Encoding.Raw,
        format=crypto_serialization.PublicFormat.Raw,
    )
    pending = store.begin(
        server_origin="https://yuki.example", client_name="Windows PC",
        public_key=public, requested_scopes=("devices:read", "devices:pair"),
        verification_uri="https://yuki.example/owner/authorize",
    )
    store.approve(user_code=pending.user_code, authenticated_owner_id="owner-1",
                  approved_scopes=("devices:read", "devices:pair"), confirm=True)
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    grant = store.redeem(device_code=pending.device_code, signature=private.sign(proof))
    class ClockProxy:
        def advance(self, seconds):
            from datetime import timedelta
            clock_value[0] += timedelta(seconds=seconds)
    return store, private, grant, ClockProxy()


def challenge_and_signature(store, private, grant, *, method="POST",
                             path="/api/devices/pair", body=b'{"device":"pc"}',
                             scope="devices:pair"):
    challenge = store.issue_request_challenge(
        access_token=grant.access_token, server_origin=grant.server_origin,
        method=method, path=path, body=body, required_scope=scope,
    )
    proof = store.request_proof_bytes(
        grant_id=grant.grant_id, challenge_id=challenge.challenge_id,
        nonce=challenge.nonce, server_origin=grant.server_origin,
        method=method, path=path, body_sha256=hashlib.sha256(body).hexdigest(),
        required_scope=scope, issued_at=challenge.issued_at,
    )
    return challenge, body, private.sign(proof)


def test_signed_owner_request_is_accepted_and_challenge_is_single_use(tmp_path):
    store, private, grant, _ = create_grant(tmp_path)
    challenge, body, signature = challenge_and_signature(store, private, grant)
    result = store.verify_request(
        access_token=grant.access_token, challenge_id=challenge.challenge_id,
        nonce=challenge.nonce, issued_at=challenge.issued_at, method="POST",
        path="/api/devices/pair", body=body, required_scope="devices:pair",
        signature=signature,
    )
    assert result.grant_id == grant.grant_id
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.verify_request(
            access_token=grant.access_token, challenge_id=challenge.challenge_id,
            nonce=challenge.nonce, issued_at=challenge.issued_at, method="POST",
            path="/api/devices/pair", body=body, required_scope="devices:pair",
            signature=signature,
        )


@pytest.mark.parametrize("change", ["method", "path", "body", "body_whitespace", "scope", "nonce", "issued_at"])
def test_signed_owner_request_rejects_tampering(tmp_path, change):
    store, private, grant, _ = create_grant(tmp_path)
    challenge, body, signature = challenge_and_signature(store, private, grant)
    values = {
        "access_token": grant.access_token, "challenge_id": challenge.challenge_id,
        "nonce": challenge.nonce, "issued_at": challenge.issued_at,
        "method": "POST", "path": "/api/devices/pair", "body": body,
        "required_scope": "devices:pair", "signature": signature,
    }
    if change == "method":
        values["method"] = "DELETE"
    elif change == "path":
        values["path"] = "/api/devices/revoke"
    elif change == "body":
        values["body"] = b'{"device":"other"}'
    elif change == "body_whitespace":
        values["body"] = b'{ "device" : "pc" }'
    elif change == "scope":
        values["required_scope"] = "devices:read"
    elif change == "nonce":
        values["nonce"] = "A" * 43
    elif change == "issued_at":
        values["issued_at"] += 1
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.verify_request(**values)


def test_signed_owner_request_rejects_wrong_private_key(tmp_path):
    store, _, grant, _ = create_grant(tmp_path)
    wrong = ed25519.Ed25519PrivateKey.generate()
    challenge = store.issue_request_challenge(
        access_token=grant.access_token, server_origin=grant.server_origin,
        method="GET", path="/api/devices", body=b"", required_scope="devices:read",
    )
    proof = store.request_proof_bytes(
        grant_id=grant.grant_id, challenge_id=challenge.challenge_id,
        nonce=challenge.nonce, server_origin=grant.server_origin, method="GET",
        path="/api/devices", body_sha256=hashlib.sha256(b"").hexdigest(),
        required_scope="devices:read", issued_at=challenge.issued_at,
    )
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.verify_request(
            access_token=grant.access_token, challenge_id=challenge.challenge_id,
            nonce=challenge.nonce, issued_at=challenge.issued_at, method="GET",
            path="/api/devices", body=b"", required_scope="devices:read",
            signature=wrong.sign(proof),
        )


def test_signed_owner_request_rejects_expired_challenge_and_revoked_grant(tmp_path):
    store, private, grant, clock = create_grant(tmp_path)
    challenge, body, signature = challenge_and_signature(store, private, grant)
    clock.advance(61)
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.verify_request(
            access_token=grant.access_token, challenge_id=challenge.challenge_id,
            nonce=challenge.nonce, issued_at=challenge.issued_at, method="POST",
            path="/api/devices/pair", body=body, required_scope="devices:pair",
            signature=signature,
        )

    store2, private2, grant2, _ = create_grant(tmp_path / "second")
    challenge2, body2, signature2 = challenge_and_signature(store2, private2, grant2)
    assert store2.revoke(authenticated_owner_id=grant2.owner_id,
                         grant_id=grant2.grant_id, confirm=True)
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store2.verify_request(
            access_token=grant2.access_token, challenge_id=challenge2.challenge_id,
            nonce=challenge2.nonce, issued_at=challenge2.issued_at, method="POST",
            path="/api/devices/pair", body=body2, required_scope="devices:pair",
            signature=signature2,
        )


@pytest.mark.parametrize("path", [
    "/api//devices", "/api/../devices", "/api/%2Fdevices",
    "/api/%2fdevices", "/api/%41devices", "/api/devices?owner=1", "/api\\\\devices",
])
def test_request_challenge_rejects_ambiguous_paths(tmp_path, path):
    store, _, grant, _ = create_grant(tmp_path)
    with pytest.raises(ValueError, match="request_path_invalid"):
        store.issue_request_challenge(
            access_token=grant.access_token, server_origin=grant.server_origin,
            method="GET", path=path, body=b"", required_scope="devices:read",
        )

def test_signed_request_challenge_issuance_is_rate_limited_per_grant(tmp_path):
    store, _, grant, _ = create_grant(tmp_path)
    for _ in range(30):
        store.issue_request_challenge(
            access_token=grant.access_token, server_origin=grant.server_origin,
            method="GET", path="/api/devices", body=b"",
            required_scope="devices:read",
        )
    with pytest.raises(OwnerDeviceAuthorizationError, match="request_challenge_rate_limited"):
        store.issue_request_challenge(
            access_token=grant.access_token, server_origin=grant.server_origin,
            method="GET", path="/api/devices", body=b"",
            required_scope="devices:read",
        )

def test_signed_request_rate_limit_includes_exact_sixty_second_boundary(tmp_path):
    store, _, grant, clock = create_grant(tmp_path)
    for _ in range(30):
        store.issue_request_challenge(
            access_token=grant.access_token, server_origin=grant.server_origin,
            method="GET", path="/api/devices", body=b"",
            required_scope="devices:read",
        )
    clock.advance(60)
    with pytest.raises(OwnerDeviceAuthorizationError, match="request_challenge_rate_limited"):
        store.issue_request_challenge(
            access_token=grant.access_token, server_origin=grant.server_origin,
            method="GET", path="/api/devices", body=b"",
            required_scope="devices:read",
        )


def test_signed_request_challenge_rejects_noncanonical_origin(tmp_path):
    store, _, grant, _ = create_grant(tmp_path)
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.issue_request_challenge(
            access_token=grant.access_token,
            server_origin="https://attacker.example",
            method="GET", path="/api/devices", body=b"",
            required_scope="devices:read",
        )


def test_failed_signature_does_not_consume_valid_challenge(tmp_path):
    store, private, grant, _ = create_grant(tmp_path)
    challenge, body, _ = challenge_and_signature(store, private, grant)
    attacker = ed25519.Ed25519PrivateKey.generate()
    proof = store.request_proof_bytes(
        grant_id=grant.grant_id, challenge_id=challenge.challenge_id,
        nonce=challenge.nonce, server_origin=grant.server_origin,
        method="POST", path="/api/devices/pair",
        body_sha256=hashlib.sha256(body).hexdigest(),
        required_scope="devices:pair", issued_at=challenge.issued_at,
    )
    invalid_signature = attacker.sign(proof)
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.verify_request(
            access_token=grant.access_token, challenge_id=challenge.challenge_id,
            nonce=challenge.nonce, issued_at=challenge.issued_at, method="POST",
            path="/api/devices/pair", body=body, required_scope="devices:pair",
            signature=invalid_signature,
        )

    valid_signature = private.sign(proof)
    result = store.verify_request(
        access_token=grant.access_token, challenge_id=challenge.challenge_id,
        nonce=challenge.nonce, issued_at=challenge.issued_at, method="POST",
        path="/api/devices/pair", body=body, required_scope="devices:pair",
        signature=valid_signature,
    )
    assert result.grant_id == grant.grant_id
