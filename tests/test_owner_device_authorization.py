from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from concurrent.futures import ThreadPoolExecutor

import pytest

crypto_serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")

from core.owner_device_authorization import (
    OwnerDeviceAuthorizationError,
    OwnerDeviceAuthorizationStore,
    owner_authorization_proof_bytes,
    _origin,
)


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 5, tzinfo=timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += timedelta(seconds=seconds)


def setup_request(tmp_path, clock=None):
    clock = clock or Clock()
    store = OwnerDeviceAuthorizationStore(tmp_path / "owner-grants.sqlite3", clock=clock)
    private = ed25519.Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=crypto_serialization.Encoding.Raw,
        format=crypto_serialization.PublicFormat.Raw,
    )
    pending = store.begin(
        server_origin="https://yuki.example",
        client_name="Windows PC",
        public_key=public,
        requested_scopes=("devices:read", "devices:pair", "devices:revoke"),
        verification_uri="https://yuki.example/owner/authorize",
    )
    return store, private, pending, clock


def approve(store, pending, owner="owner-1", scopes=("devices:read", "devices:pair")):
    store.approve(user_code=pending.user_code, authenticated_owner_id=owner,
                  approved_scopes=scopes, confirm=True)


def test_owner_authorization_requires_explicit_confirmation(tmp_path):
    store, _, pending, _ = setup_request(tmp_path)
    with pytest.raises(OwnerDeviceAuthorizationError, match="explicit_owner_confirmation_required"):
        store.approve(user_code=pending.user_code, authenticated_owner_id="owner-1",
                      approved_scopes=("devices:read",), confirm=False)


def test_owner_authorization_rejects_scope_escalation(tmp_path):
    store, _, pending, _ = setup_request(tmp_path)
    with pytest.raises(OwnerDeviceAuthorizationError, match="approved_scope_exceeds_request"):
        store.approve(user_code=pending.user_code, authenticated_owner_id="owner-1",
                      approved_scopes=("workflow:approve",), confirm=True)


def test_owner_authorization_approves_and_redeems_once_with_bound_key(tmp_path):
    store, private, pending, _ = setup_request(tmp_path)
    approve(store, pending)
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    grant = store.redeem(device_code=pending.device_code, signature=private.sign(proof))
    assert grant.owner_id == "owner-1"
    assert grant.server_origin == "https://yuki.example"
    assert grant.scopes == ("devices:pair", "devices:read")
    assert grant.access_token
    assert len(grant.public_key_fingerprint) == 64
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.redeem(device_code=pending.device_code, signature=private.sign(proof))


def test_owner_authorization_rejects_wrong_key_and_wrong_origin(tmp_path):
    store, _, pending, _ = setup_request(tmp_path)
    approve(store, pending)
    wrong = ed25519.Ed25519PrivateKey.generate()
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.redeem(device_code=pending.device_code, signature=wrong.sign(proof))


def test_owner_authorization_denial_cannot_be_redeemed(tmp_path):
    store, private, pending, _ = setup_request(tmp_path)
    store.deny(user_code=pending.user_code, authenticated_owner_id="owner-1", confirm=True)
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.redeem(device_code=pending.device_code, signature=private.sign(proof))


def test_owner_authorization_expiry_prevents_approval(tmp_path):
    store, _, pending, clock = setup_request(tmp_path)
    clock.advance(601)
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        approve(store, pending)


def test_owner_grants_are_owner_scoped_and_revocable(tmp_path):
    store, private, pending, _ = setup_request(tmp_path)
    approve(store, pending)
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    grant = store.redeem(device_code=pending.device_code, signature=private.sign(proof))
    assert store.list_grants(authenticated_owner_id="owner-1")[0].grant_id == grant.grant_id
    assert store.list_grants(authenticated_owner_id="owner-2") == ()
    assert store.revoke(authenticated_owner_id="owner-2", grant_id=grant.grant_id, confirm=True) is False
    assert store.revoke(authenticated_owner_id="owner-1", grant_id=grant.grant_id, confirm=True) is True
    assert store.list_grants(authenticated_owner_id="owner-1")[0].revoked_at is not None


def test_owner_authorization_rejects_non_https_or_cross_origin_urls(tmp_path):
    store = OwnerDeviceAuthorizationStore(tmp_path / "owner-grants.sqlite3")
    private = ed25519.Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=crypto_serialization.Encoding.Raw,
        format=crypto_serialization.PublicFormat.Raw,
    )
    with pytest.raises(ValueError, match="server_origin_must_be_https_origin"):
        store.begin(server_origin="http://yuki.example", client_name="PC", public_key=public,
                    requested_scopes=("devices:read",), verification_uri="http://yuki.example/verify")
    with pytest.raises(ValueError, match="verification_uri_must_be_same_origin_https"):
        store.begin(server_origin="https://yuki.example", client_name="PC", public_key=public,
                    requested_scopes=("devices:read",), verification_uri="https://evil.example/verify")


def test_owner_authorization_proof_is_origin_bound(tmp_path):
    store, private, pending, _ = setup_request(tmp_path)
    approve(store, pending)
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://other.example",
    )
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.redeem(device_code=pending.device_code, signature=private.sign(proof))

def test_owner_code_attempt_limit_persists_across_store_instances(tmp_path):
    database = tmp_path / "owner-grants.sqlite3"
    first = OwnerDeviceAuthorizationStore(database)
    second = OwnerDeviceAuthorizationStore(database)
    for _ in range(10):
        assert first.allow_owner_code_attempt(authenticated_owner_id="owner-1") is True
    assert second.allow_owner_code_attempt(authenticated_owner_id="owner-1") is False
    assert second.allow_owner_code_attempt(authenticated_owner_id="owner-2") is True

def test_device_poll_status_is_minimal_and_rate_limit_persists(tmp_path):
    store, _, pending, _ = setup_request(tmp_path)
    second = OwnerDeviceAuthorizationStore(store.database_path)
    result = second.poll(device_code=pending.device_code)
    assert result["status"] == "authorization_pending"
    assert set(result) == {"status", "expires_at", "interval_seconds"}
    for _ in range(29):
        second.poll(device_code=pending.device_code)
    assert store.poll(device_code=pending.device_code)["status"] == "slow_down"

def test_unknown_device_code_polls_do_not_create_rate_limit_rows(tmp_path):
    store, _, pending, _ = setup_request(tmp_path)
    for index in range(25):
        guessed = f"unknown-device-code-{index:04d}".ljust(32, "x")
        with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
            store.poll(device_code=guessed)
    with store._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM owner_authorization_poll_attempts").fetchone()[0] == 0
    assert store.poll(device_code=pending.device_code)["status"] == "authorization_pending"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://[2001:0db8:0000:0000:0000:0000:0000:0001]", "https://[2001:db8::1]"),
        ("https://192.0.2.10:443", "https://192.0.2.10"),
        ("https://EXAMPLE.COM:8443/", "https://example.com:8443"),
        ("https://bücher.example/", "https://xn--bcher-kva.example"),
    ],
)
def test_owner_authorization_canonicalizes_https_origins(value, expected):
    assert _origin(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "https://[not-an-ipv6-address]",
        "https://example.com:invalid",
        "https://example.com./",
        "https://user@example.com",
        "https://example.com/path",
        "https://bad_host.example",
        "https://-bad.example",
        "https://bad-.example",
        "https://a..example",
    ],
)
def test_owner_authorization_rejects_malformed_origin_authorities(value):
    with pytest.raises(ValueError):
        _origin(value)

def test_non_ascii_device_code_is_rejected_without_encoding_error(tmp_path):
    store, _, pending, _ = setup_request(tmp_path)
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.redeem(device_code="é" * 32, signature=b"0" * 64)
    with pytest.raises(ValueError, match="device_code_invalid"):
        owner_authorization_proof_bytes(
            transaction_id=pending.transaction_id,
            device_code="é" * 32,
            server_origin="https://yuki.example",
        )
    assert store.poll(device_code=pending.device_code)["status"] == "authorization_pending"

def test_poll_source_rate_limit_is_persistent_and_hashes_peer_ip(tmp_path):
    store, _, pending, _ = setup_request(tmp_path)
    assert store.allow_poll_source_attempt(peer_ip="2001:0db8::1", max_attempts=2)
    second = OwnerDeviceAuthorizationStore(store.database_path)
    assert second.allow_poll_source_attempt(peer_ip="2001:db8:0:0:0:0:0:1", max_attempts=2) is True
    assert second.allow_poll_source_attempt(peer_ip="2001:db8::1", max_attempts=2) is False
    with store._connect() as db:
        rows = db.execute("SELECT source_hash FROM owner_authorization_poll_sources").fetchall()
        assert len(rows) == 2
        assert all(len(row["source_hash"]) == 64 for row in rows)
    assert store.poll(device_code=pending.device_code)["status"] == "authorization_pending"


@pytest.mark.parametrize("peer_ip", ["not-an-ip", "", "example.com"])
def test_poll_source_rate_limit_rejects_non_ip_peer_addresses(tmp_path, peer_ip):
    store, _, _, _ = setup_request(tmp_path)
    with pytest.raises(ValueError, match="poll_source_invalid"):
        store.allow_poll_source_attempt(peer_ip=peer_ip)

def test_poll_source_rate_limit_enforces_global_ceiling(tmp_path):
    store, _, _, _ = setup_request(tmp_path)
    assert store.allow_poll_source_attempt(
        peer_ip="192.0.2.1", max_attempts=10, max_total_attempts=2,
    )
    assert store.allow_poll_source_attempt(
        peer_ip="192.0.2.2", max_attempts=10, max_total_attempts=2,
    )
    assert store.allow_poll_source_attempt(
        peer_ip="192.0.2.3", max_attempts=10, max_total_attempts=2,
    ) is False

def test_owner_grant_revocation_invalidates_unconsumed_signed_challenge(tmp_path):
    store, private, pending, _ = setup_request(tmp_path)
    approve(store, pending, scopes=("devices:read",))
    enrollment_proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id,
        device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    grant = store.redeem(
        device_code=pending.device_code,
        signature=private.sign(enrollment_proof),
    )
    challenge = store.issue_request_challenge(
        access_token=grant.access_token,
        server_origin="https://yuki.example",
        method="GET",
        path="/v1/devices",
        body=b"",
        required_scope="devices:read",
    )
    proof = store.request_proof_bytes(
        grant_id=grant.grant_id,
        challenge_id=challenge.challenge_id,
        nonce=challenge.nonce,
        server_origin="https://yuki.example",
        method="GET",
        path="/v1/devices",
        body_sha256=hashlib.sha256(b"").hexdigest(),
        required_scope="devices:read",
        issued_at=challenge.issued_at,
    )
    assert store.revoke(
        authenticated_owner_id="owner-1", grant_id=grant.grant_id, confirm=True
    ) is True
    assert store.revoke(
        authenticated_owner_id="owner-1", grant_id=grant.grant_id, confirm=True
    ) is False
    with store._connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM owner_request_challenges WHERE grant_id=?",
            (grant.grant_id,),
        ).fetchone()[0] == 0
    with pytest.raises(OwnerDeviceAuthorizationError, match="authorization_not_available"):
        store.verify_request(
            access_token=grant.access_token,
            challenge_id=challenge.challenge_id,
            nonce=challenge.nonce,
            issued_at=challenge.issued_at,
            method="GET",
            path="/v1/devices",
            body=b"",
            required_scope="devices:read",
            signature=private.sign(proof),
        )


def test_owner_grant_revocation_is_owner_scoped_and_requires_confirmation(tmp_path):
    store, private, pending, _ = setup_request(tmp_path)
    approve(store, pending, scopes=("devices:read",))
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id,
        device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    grant = store.redeem(device_code=pending.device_code, signature=private.sign(proof))
    with pytest.raises(OwnerDeviceAuthorizationError, match="explicit_owner_confirmation_required"):
        store.revoke(
            authenticated_owner_id="owner-1", grant_id=grant.grant_id, confirm=False
        )
    assert store.revoke(
        authenticated_owner_id="another-owner", grant_id=grant.grant_id, confirm=True
    ) is False
    assert store.revoke(
        authenticated_owner_id="owner-1", grant_id=grant.grant_id, confirm=True
    ) is True

def test_owner_grant_lifecycle_audit_is_append_only_and_owner_scoped(tmp_path):
    store, private, pending, _ = setup_request(tmp_path)
    approve(store, pending, scopes=("devices:read",))
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id,
        device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    grant = store.redeem(
        device_code=pending.device_code,
        signature=private.sign(proof),
    )
    issued = store.list_grant_events(
        authenticated_owner_id="owner-1", grant_id=grant.grant_id
    )
    assert [event.event_type for event in issued] == ["issued"]
    assert issued[0].actor_owner_id == "owner-1"
    assert store.list_grant_events(
        authenticated_owner_id="another-owner", grant_id=grant.grant_id
    ) == ()

    assert store.revoke(
        authenticated_owner_id="owner-1", grant_id=grant.grant_id, confirm=True
    ) is True
    events = store.list_grant_events(
        authenticated_owner_id="owner-1", grant_id=grant.grant_id
    )
    assert [event.event_type for event in events] == ["issued", "revoked"]
    assert events[0].event_id < events[1].event_id

    with store._connect() as db:
        with pytest.raises(Exception, match="append-only"):
            db.execute(
                "UPDATE owner_device_grant_events SET event_type='issued' WHERE event_id=?",
                (events[0].event_id,),
            )
        with pytest.raises(Exception, match="retained"):
            db.execute(
                "DELETE FROM owner_device_grant_events WHERE event_id=?",
                (events[0].event_id,),
            )

def test_owner_approval_and_denial_decisions_are_audited_without_code_material(tmp_path):
    store, _, approved, _ = setup_request(tmp_path)
    approve(store, approved, scopes=("devices:read",))
    approved_events = store.list_authorization_decisions(
        authenticated_owner_id="owner-1", transaction_id=approved.transaction_id
    )
    assert [event.event_type for event in approved_events] == ["approved"]
    assert approved_events[0].owner_id == "owner-1"

    _, _, denied, _ = setup_request(tmp_path / "denied")
    store.deny(
        user_code=denied.user_code, authenticated_owner_id="owner-1", confirm=True
    )
    denied_events = store.list_authorization_decisions(
        authenticated_owner_id="owner-1", transaction_id=denied.transaction_id
    )
    assert [event.event_type for event in denied_events] == ["denied"]
    assert store.list_authorization_decisions(
        authenticated_owner_id="another-owner", transaction_id=approved.transaction_id
    ) == ()

    with store._connect() as db:
        with pytest.raises(Exception, match="append-only"):
            db.execute(
                "UPDATE owner_authorization_decisions SET event_type='denied' WHERE event_id=?",
                (approved_events[0].event_id,),
            )
        with pytest.raises(Exception, match="retained"):
            db.execute(
                "DELETE FROM owner_authorization_decisions WHERE event_id=?",
                (approved_events[0].event_id,),
            )

def test_concurrent_redemption_issues_exactly_one_owner_grant(tmp_path):
    store, private, pending, _ = setup_request(tmp_path)
    approve(store, pending, scopes=("devices:read",))
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id,
        device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    signature = private.sign(proof)

    def redeem_once():
        try:
            return store.redeem(
                device_code=pending.device_code, signature=signature
            )
        except OwnerDeviceAuthorizationError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: redeem_once(), range(2)))

    grants = [result for result in results if result is not None]
    assert len(grants) == 1
    assert len(store.list_grants(authenticated_owner_id="owner-1")) == 1
    events = store.list_grant_events(
        authenticated_owner_id="owner-1", grant_id=grants[0].grant_id
    )
    assert [event.event_type for event in events] == ["issued"]

