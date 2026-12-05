from __future__ import annotations

import asyncio
import base64
import hashlib
import json

import pytest

cryptography = pytest.importorskip("cryptography.hazmat.primitives.serialization")
ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")

from api.owner_device_authorization import AuthenticatedOwnerDeviceAuthorizationAPI
from core.auth import SingleOwnerAuthService
from core.owner_device_authorization import OwnerDeviceAuthorizationStore, owner_authorization_proof_bytes


class Downstream:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b""})


def request(app, path, *, method="GET", token=None, payload=None):
    body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    headers = [(b"content-type", b"application/json")]
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    events = [{"type": "http.request", "body": body, "more_body": False}]
    sent = []

    async def receive():
        return events.pop(0)

    async def send(message):
        sent.append(message)

    asyncio.run(app({
        "type": "http", "method": method, "path": path,
        "headers": headers, "query_string": b"", "client": ("192.0.2.10", 43210),
    }, receive, send))
    start = next(item for item in sent if item["type"] == "http.response.start")
    response_body = next(item for item in sent if item["type"] == "http.response.body")["body"]
    return start["status"], json.loads(response_body or b"{}")


def setup(tmp_path):
    auth = SingleOwnerAuthService(str(tmp_path / "auth.sqlite3"), password_iterations=100_000)
    auth.bootstrap_owner("owner", "a-long-test-password")
    token = auth.authenticate("owner", "a-long-test-password").token
    store = OwnerDeviceAuthorizationStore(tmp_path / "owner-grants.sqlite3")
    private = ed25519.Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=cryptography.Encoding.Raw,
        format=cryptography.PublicFormat.Raw,
    )
    pending = store.begin(
        server_origin="https://yuki.example", client_name="Windows PC",
        public_key=public, requested_scopes=("devices:read", "devices:pair"),
        verification_uri="https://yuki.example/owner/authorize",
    )
    return auth, token, store, pending, private


def test_owner_approval_requires_authenticated_session_and_explicit_confirmation(tmp_path):
    auth, token, store, pending, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    status, _ = request(api, "/v1/owner-device/authorizations/approve", method="POST",
                        payload={"user_code": pending.user_code, "scopes": ["devices:read"], "confirm": True})
    assert status == 401
    status, _ = request(api, "/v1/owner-device/authorizations/approve", method="POST", token=token,
                        payload={"user_code": pending.user_code, "scopes": ["devices:read"], "confirm": False})
    assert status == 400
    assert store.list_grants(authenticated_owner_id="owner") == ()


def test_owner_approval_inventory_and_revocation_use_safe_projection(tmp_path):
    auth, token, store, pending, private = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    status, body = request(
        api, "/v1/owner-device/authorizations/approve", method="POST", token=token,
        payload={"user_code": pending.user_code, "scopes": ["devices:read"], "confirm": True},
    )
    assert status == 200 and body == {"approved": True}
    proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    store.redeem(device_code=pending.device_code, signature=private.sign(proof))
    status, body = request(api, "/v1/owner-device/grants", token=token)
    assert status == 200
    assert len(body["grants"]) == 1
    assert set(body["grants"][0]) == {
        "grant_id", "client_name", "server_origin", "public_key_fingerprint",
        "scopes", "created_at", "expires_at", "revoked_at",
    }
    grant_id = body["grants"][0]["grant_id"]
    status, body = request(
        api, "/v1/owner-device/grants/" + grant_id, method="DELETE",
        token=token, payload={"confirm": True},
    )
    assert status == 200 and body == {"revoked": True}


def test_owner_management_rejects_duplicate_authorization_headers(tmp_path):
    auth, token, store, _, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    body = b"{}"
    events = [{"type": "http.request", "body": body, "more_body": False}]
    sent = []

    async def receive():
        return events.pop(0)

    async def send(message):
        sent.append(message)

    asyncio.run(api({
        "type": "http", "method": "GET", "path": "/v1/owner-device/grants",
        "headers": [
            (b"authorization", ("Bearer " + token).encode()),
            (b"authorization", ("Bearer " + token).encode()),
        ],
    }, receive, send))
    assert next(item for item in sent if item["type"] == "http.response.start")["status"] == 401

def test_owner_code_verification_is_rate_limited_across_requests(tmp_path):
    auth, token, store, _, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    payload = {"user_code": "AAAA-BBBB-CCCC", "scopes": ["devices:read"], "confirm": True}
    for _ in range(10):
        status, _ = request(api, "/v1/owner-device/authorizations/approve",
                            method="POST", token=token, payload=payload)
        assert status == 404
    status, body = request(api, "/v1/owner-device/authorizations/approve",
                           method="POST", token=token, payload=payload)
    assert status == 429 and body == {"error": "owner_code_rate_limited"}

def test_device_polling_returns_only_status_and_requires_no_owner_session(tmp_path):
    auth, _, store, pending, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    status, body = request(
        api, "/v1/owner-device/authorizations/poll", method="POST",
        payload={"device_code": pending.device_code},
    )
    assert status == 200
    assert body["status"] == "authorization_pending"
    assert body["interval_seconds"] == 5
    assert set(body) == {"status", "expires_at", "interval_seconds"}


def test_device_polling_slows_down_after_persistent_rate_limit(tmp_path):
    auth, _, store, pending, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    for _ in range(30):
        status, body = request(
            api, "/v1/owner-device/authorizations/poll", method="POST",
            payload={"device_code": pending.device_code},
        )
        assert status == 200 and body["status"] == "authorization_pending"
    status, body = request(
        api, "/v1/owner-device/authorizations/poll", method="POST",
        payload={"device_code": pending.device_code},
    )
    assert status == 200 and body == {"status": "slow_down", "interval_seconds": 10}


@pytest.mark.parametrize(
    ("headers", "body", "expected_status"),
    [
        ([], b'{"device_code":"abcdefghijklmnopqrstuvwxyz123456"}', 415),
        ([(b"content-type", b"application/json")],
         b'{"device_code":"abcdefghijklmnopqrstuvwxyz123456","device_code":"zyxwvutsrqponmlkjihgfedcba654321"}',
         400),
    ],
)
def test_device_poll_rejects_missing_content_type_and_duplicate_json_keys(
    tmp_path, headers, body, expected_status,
):
    auth, _, store, _, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    events = [{"type": "http.request", "body": body, "more_body": False}]
    sent = []

    async def receive():
        return events.pop(0)

    async def send(message):
        sent.append(message)

    asyncio.run(api({
        "type": "http", "method": "POST",
        "path": "/v1/owner-device/authorizations/poll",
        "headers": headers, "query_string": b"",
        "client": ("192.0.2.10", 43210),
    }, receive, send))
    start = next(item for item in sent if item["type"] == "http.response.start")
    assert start["status"] == expected_status

def test_device_polling_is_rate_limited_by_transport_peer(tmp_path):
    auth, _, store, pending, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    for _ in range(120):
        status, body = request(
            api, "/v1/owner-device/authorizations/poll", method="POST",
            payload={"device_code": pending.device_code},
        )
        assert status == 200 and body["status"] in {"authorization_pending", "slow_down"}
    status, body = request(
        api, "/v1/owner-device/authorizations/poll", method="POST",
        payload={"device_code": pending.device_code},
    )
    assert status == 429 and body == {"error": "poll_rate_limited"}


def test_device_polling_fails_closed_without_transport_peer(tmp_path):
    auth, _, store, pending, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    body = json.dumps({"device_code": pending.device_code}).encode()
    events = [{"type": "http.request", "body": body, "more_body": False}]
    sent = []

    async def receive():
        return events.pop(0)

    async def send(message):
        sent.append(message)

    asyncio.run(api({
        "type": "http", "method": "POST",
        "path": "/v1/owner-device/authorizations/poll",
        "headers": [(b"content-type", b"application/json")],
        "query_string": b"",
    }, receive, send))
    start = next(item for item in sent if item["type"] == "http.response.start")
    assert start["status"] == 503



def test_device_polling_uses_explicit_trusted_peer_resolver(tmp_path):
    auth, _, store, pending, _ = setup(tmp_path)
    observed = []

    def trusted_resolver(scope):
        observed.append(scope.get("client"))
        # In production this resolver must verify the immediate peer against
        # configured proxy CIDRs before consulting forwarded client metadata.
        return "198.51.100.24"

    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, poll_peer_resolver=trusted_resolver,
    )
    status, body = request(
        api, "/v1/owner-device/authorizations/poll", method="POST",
        payload={"device_code": pending.device_code},
    )
    assert status == 200 and body["status"] == "authorization_pending"
    assert observed == [("192.0.2.10", 43210)]
    with store._connect() as db:
        row = db.execute(
            "SELECT source_hash FROM owner_authorization_poll_sources"
        ).fetchone()
    assert row["source_hash"] == hashlib.sha256(b"198.51.100.24").hexdigest()


def test_device_polling_rejects_untrusted_peer_resolver_failure(tmp_path):
    auth, _, store, pending, _ = setup(tmp_path)

    def untrusted_resolver(scope):
        raise RuntimeError("proxy trust configuration unavailable")

    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, poll_peer_resolver=untrusted_resolver,
    )
    status, body = request(
        api, "/v1/owner-device/authorizations/poll", method="POST",
        payload={"device_code": pending.device_code},
    )
    assert status == 503 and body == {"error": "poll_source_unavailable"}



def test_device_polling_rejects_invalid_address_from_peer_resolver(tmp_path):
    auth, _, store, pending, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store,
        poll_peer_resolver=lambda scope: "not-an-ip-address",
    )
    status, body = request(
        api, "/v1/owner-device/authorizations/poll", method="POST",
        payload={"device_code": pending.device_code},
    )
    assert status == 503 and body == {"error": "poll_source_unavailable"}



def test_api_canonical_origin_is_explicit_and_normalized(tmp_path):
    auth, _, store, _, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://YUKI.example:443/",
    )
    assert api.canonical_server_origin == "https://yuki.example"


@pytest.mark.parametrize("origin", [
    "http://yuki.example",
    "https://user:pass@yuki.example",
    "https://yuki.example/path",
    "https://yuki.example?host=attacker.example",
    "https://yuki.example#fragment",
    "https://yuki.example.",
])
def test_api_rejects_invalid_configured_canonical_origin(tmp_path, origin):
    auth, _, store, _, _ = setup(tmp_path)
    with pytest.raises(ValueError):
        AuthenticatedOwnerDeviceAuthorizationAPI(
            Downstream(), auth, store, canonical_server_origin=origin,
        )


def test_public_begin_uses_configured_origin_and_returns_one_time_codes(tmp_path):
    auth, _, store, _, private = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://Yuki.example:443/",
    )
    public_key = private.public_key().public_bytes(
        encoding=cryptography.Encoding.Raw,
        format=cryptography.PublicFormat.Raw,
    )
    status, body = request(
        api, "/v1/owner-device/authorizations/begin", method="POST",
        payload={
            "client_name": "Yuki Windows",
            "public_key": base64.urlsafe_b64encode(public_key).decode().rstrip("="),
            "scopes": ["devices:read"],
        },
    )
    assert status == 201
    assert body["device_code"] and body["user_code"]
    assert body["verification_uri"] == "https://yuki.example/device/authorize"
    assert body["interval_seconds"] == 5
    with store._connect() as db:
        row = db.execute(
            "SELECT server_origin,device_code_hash,user_code_hash FROM owner_authorization_requests"
        ).fetchone()
    assert row["server_origin"] == "https://yuki.example"
    assert row["device_code_hash"] != body["device_code"]
    assert row["user_code_hash"] != body["user_code"]


def test_public_begin_is_disabled_without_configured_origin(tmp_path):
    auth, _, store, _, private = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    key = private.public_key().public_bytes(
        encoding=cryptography.Encoding.Raw,
        format=cryptography.PublicFormat.Raw,
    )
    status, body = request(
        api, "/v1/owner-device/authorizations/begin", method="POST",
        payload={"client_name":"Desktop","public_key":base64.b64encode(key).decode(),
                 "scopes":["devices:read"]},
    )
    assert status == 503 and body == {"error":"device_enrollment_unavailable"}


def test_public_begin_rejects_invalid_key_and_scope(tmp_path):
    auth, _, store, _, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://yuki.example",
    )
    status, body = request(
        api, "/v1/owner-device/authorizations/begin", method="POST",
        payload={"client_name":"Desktop","public_key":"not-a-key","scopes":["admin:*"]},
    )
    assert status == 400 and body == {"error":"invalid_request"}


def test_public_redemption_requires_ed25519_proof_and_issues_token_once(tmp_path):
    auth, owner_token, store, _, private = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://yuki.example",
    )
    public_key = private.public_key().public_bytes(
        encoding=cryptography.Encoding.Raw,
        format=cryptography.PublicFormat.Raw,
    )
    status, enrollment = request(
        api, "/v1/owner-device/authorizations/begin", method="POST",
        payload={
            "client_name": "Yuki Windows",
            "public_key": base64.urlsafe_b64encode(public_key).decode().rstrip("="),
            "scopes": ["devices:read"],
        },
    )
    assert status == 201
    assert enrollment["transaction_id"]
    status, _ = request(
        api, "/v1/owner-device/authorizations/approve", method="POST",
        token=owner_token,
        payload={"user_code": enrollment["user_code"], "scopes": ["devices:read"], "confirm": True},
    )
    assert status == 200
    proof = owner_authorization_proof_bytes(
        transaction_id=enrollment["transaction_id"],
        device_code=enrollment["device_code"],
        server_origin="https://yuki.example",
    )
    signature = private.sign(proof)
    status, redeemed = request(
        api, "/v1/owner-device/authorizations/redeem", method="POST",
        payload={
            "device_code": enrollment["device_code"],
            "signature": base64.urlsafe_b64encode(signature).decode().rstrip("="),
        },
    )
    assert status == 200
    assert redeemed["access_token"] and redeemed["grant_id"]
    assert redeemed["scopes"] == ["devices:read"]
    assert redeemed["server_origin"] == "https://yuki.example"
    with store._connect() as db:
        row = db.execute(
            "SELECT token_hash FROM owner_device_grants WHERE grant_id=?",
            (redeemed["grant_id"],),
        ).fetchone()
    assert row["token_hash"] != redeemed["access_token"]
    status, second = request(
        api, "/v1/owner-device/authorizations/redeem", method="POST",
        payload={
            "device_code": enrollment["device_code"],
            "signature": base64.urlsafe_b64encode(signature).decode().rstrip("="),
        },
    )
    assert status == 404 and second == {"error": "authorization_not_available"}


def test_public_redemption_rejects_invalid_signature_without_consuming_request(tmp_path):
    auth, owner_token, store, _, private = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://yuki.example",
    )
    public_key = private.public_key().public_bytes(
        encoding=cryptography.Encoding.Raw,
        format=cryptography.PublicFormat.Raw,
    )
    status, enrollment = request(
        api, "/v1/owner-device/authorizations/begin", method="POST",
        payload={"client_name":"Desktop","public_key":base64.urlsafe_b64encode(public_key).decode().rstrip("="),
                 "scopes":["devices:read"]},
    )
    assert status == 201
    status, _ = request(
        api, "/v1/owner-device/authorizations/approve", method="POST", token=owner_token,
        payload={"user_code":enrollment["user_code"],"scopes":["devices:read"],"confirm":True},
    )
    assert status == 200
    wrong_key = ed25519.Ed25519PrivateKey.generate()
    bad_signature = wrong_key.sign(owner_authorization_proof_bytes(
        transaction_id=enrollment["transaction_id"],
        device_code=enrollment["device_code"],
        server_origin="https://yuki.example",
    ))
    payload = {"device_code":enrollment["device_code"],
               "signature":base64.urlsafe_b64encode(bad_signature).decode().rstrip("=")}
    status, body = request(api, "/v1/owner-device/authorizations/redeem", method="POST", payload=payload)
    assert status == 404 and body == {"error":"authorization_not_available"}
    good_signature = private.sign(owner_authorization_proof_bytes(
        transaction_id=enrollment["transaction_id"],
        device_code=enrollment["device_code"],
        server_origin="https://yuki.example",
    ))
    payload["signature"] = base64.urlsafe_b64encode(good_signature).decode().rstrip("=")
    status, body = request(api, "/v1/owner-device/authorizations/redeem", method="POST", payload=payload)
    assert status == 200 and body["access_token"]



def test_grant_challenge_binds_exact_method_path_body_and_scope(tmp_path):
    auth, _, store, pending, private = setup(tmp_path)
    store.approve(user_code=pending.user_code, authenticated_owner_id="owner",
                  approved_scopes=["devices:read"], confirm=True)
    signature = private.sign(owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    ))
    grant = store.redeem(device_code=pending.device_code, signature=signature)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://yuki.example",
    )
    target_body = b'{"device":"windows-01"}'
    status, challenge = request(
        api, "/v1/owner-device/grants/challenge", method="POST",
        payload={
            "access_token": grant.access_token,
            "method": "POST",
            "path": "/v1/devices/pair",
            "body": base64.urlsafe_b64encode(target_body).decode().rstrip("="),
            "required_scope": "devices:read",
        },
    )
    assert status == 200
    assert challenge["challenge_id"] and challenge["nonce"]
    assert challenge["issued_at"] and challenge["expires_at"]
    proof = store.request_proof_bytes(
        grant_id=grant.grant_id, challenge_id=challenge["challenge_id"],
        nonce=challenge["nonce"], server_origin="https://yuki.example",
        method="POST", path="/v1/devices/pair",
        body_sha256=hashlib.sha256(target_body).hexdigest(),
        required_scope="devices:read", issued_at=challenge["issued_at"],
    )
    request_signature = private.sign(proof)
    verified = store.verify_request(
        access_token=grant.access_token, challenge_id=challenge["challenge_id"],
        nonce=challenge["nonce"], issued_at=challenge["issued_at"],
        method="POST", path="/v1/devices/pair", body=target_body,
        required_scope="devices:read", signature=request_signature,
    )
    assert verified.grant_id == grant.grant_id
    with pytest.raises(PermissionError):
        store.verify_request(
            access_token=grant.access_token, challenge_id=challenge["challenge_id"],
            nonce=challenge["nonce"], issued_at=challenge["issued_at"],
            method="POST", path="/v1/devices/pair", body=target_body,
            required_scope="devices:read", signature=request_signature,
        )


def test_challenge_endpoint_rejects_wrong_scope_and_unconfigured_origin(tmp_path):
    auth, _, store, pending, private = setup(tmp_path)
    store.approve(user_code=pending.user_code, authenticated_owner_id="owner",
                  approved_scopes=["devices:read"], confirm=True)
    signature = private.sign(owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    ))
    grant = store.redeem(device_code=pending.device_code, signature=signature)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    status, body = request(
        api, "/v1/owner-device/grants/challenge", method="POST",
        payload={"access_token":grant.access_token,"method":"GET","path":"/v1/devices",
                 "body":"","required_scope":"devices:read"},
    )
    assert status == 503 and body == {"error":"request_challenge_unavailable"}
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://yuki.example",
    )
    status, body = request(
        api, "/v1/owner-device/grants/challenge", method="POST",
        payload={"access_token":grant.access_token,"method":"GET","path":"/v1/devices",
                 "body":"","required_scope":"devices:revoke"},
    )
    assert status == 404 and body == {"error":"authorization_not_available"}

def test_challenge_endpoint_surfaces_persistent_rate_limit(tmp_path):
    auth, _, store, pending, private = setup(tmp_path)
    store.approve(user_code=pending.user_code, authenticated_owner_id="owner",
                  approved_scopes=["devices:read"], confirm=True)
    signature = private.sign(owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    ))
    grant = store.redeem(device_code=pending.device_code, signature=signature)
    def limited(**kwargs):
        raise OwnerDeviceAuthorizationError("request_challenge_rate_limited")
    store.issue_request_challenge = limited
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://yuki.example",
    )
    status, body = request(
        api, "/v1/owner-device/grants/challenge", method="POST",
        payload={"access_token":grant.access_token,"method":"GET","path":"/v1/devices",
                 "body":"","required_scope":"devices:read"},
    )
    assert status == 429
    assert body == {"error":"request_challenge_rate_limited"}

class _Device:
    device_id = "device_123"
    name = "Windows PC"
    created_at = "2026-01-01T00:00:00Z"
    last_seen_at = None


class _Pairing:
    def list_devices(self, owner_id):
        assert owner_id == "owner"
        return (_Device(),)


def test_signed_remote_device_inventory_uses_server_owned_scope_and_exact_body(tmp_path):
    auth, owner_token, store, pending, private = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://yuki.example",
        device_pairing=_Pairing(),
    )
    request(api, "/v1/owner-device/authorizations/approve", method="POST", token=owner_token,
            payload={"user_code":pending.user_code,"scopes":["devices:read"],"confirm":True})
    grant_proof = owner_authorization_proof_bytes(
        transaction_id=pending.transaction_id, device_code=pending.device_code,
        server_origin="https://yuki.example",
    )
    grant = store.redeem(device_code=pending.device_code, signature=private.sign(grant_proof))
    challenge = store.issue_request_challenge(
        access_token=grant.access_token, server_origin="https://yuki.example",
        method="GET", path="/v1/devices", body=b"", required_scope="devices:read",
    )
    proof = store.request_proof_bytes(
        grant_id=grant.grant_id, challenge_id=challenge.challenge_id,
        nonce=challenge.nonce, server_origin="https://yuki.example",
        method="GET", path="/v1/devices", body_sha256=hashlib.sha256(b"").hexdigest(),
        required_scope="devices:read", issued_at=challenge.issued_at,
    )
    signature = base64.urlsafe_b64encode(private.sign(proof)).decode().rstrip("=")
    def send_request():
        events=[{"type":"http.request","body":b"","more_body":False}]
        sent=[]
        async def receive(): return events.pop(0)
        async def send(message): sent.append(message)
        headers=[
            (b"authorization",f"Bearer {grant.access_token}".encode()),
            (b"x-yuki-challenge-id",challenge.challenge_id.encode()),
            (b"x-yuki-nonce",challenge.nonce.encode()),
            (b"x-yuki-issued-at",str(challenge.issued_at).encode()),
            (b"x-yuki-signature",signature.encode()),
        ]
        asyncio.run(api({"type":"http","method":"GET","path":"/v1/devices",
                         "headers":headers,"query_string":b""},receive,send))
        start=next(x for x in sent if x["type"]=="http.response.start")
        body=json.loads(next(x for x in sent if x["type"]=="http.response.body")["body"])
        return start["status"],body
    status, body = send_request()
    assert status == 200
    assert body == {"devices":[{"device_id":"device_123","name":"Windows PC",
                                "created_at":"2026-01-01T00:00:00Z","last_seen_at":None}]}
    status, _ = send_request()
    assert status == 401


def test_challenge_endpoint_rejects_client_selected_route_scope(tmp_path):
    auth, _, store, _, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://yuki.example",
        device_pairing=_Pairing(),
    )
    status, body = request(
        api, "/v1/owner-device/grants/challenge", method="POST",
        payload={"access_token":"A"*43,"method":"POST","path":"/v1/devices",
                 "body":"","required_scope":"devices:read"},
    )
    assert status == 400
    assert body == {"error":"invalid_request"}

def test_browser_session_device_inventory_is_forwarded_without_bearer_proof(tmp_path):
    auth, _, store, _, _ = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        Downstream(), auth, store, canonical_server_origin="https://yuki.example",
        device_pairing=_Pairing(),
    )
    status, body = request(api, "/v1/devices", method="GET")
    # The wrapped browser-session API owns this request when no remote bearer
    # credential or device proof headers are present.
    assert status == 404
    assert body == {}

@pytest.mark.parametrize("authorization_headers", [
    [(b"authorization", b"Basic not-a-device-token")],
    [(b"authorization", b"Bearer one"), (b"authorization", b"Bearer two")],
])
def test_invalid_or_ambiguous_bearer_never_falls_back_to_browser_session(
    tmp_path, authorization_headers
):
    auth, _, store, _, _ = setup(tmp_path)

    class SpyDownstream:
        calls = 0

        async def __call__(self, scope, receive, send):
            self.calls += 1
            await send({"type":"http.response.start","status":200,"headers":[]})
            await send({"type":"http.response.body","body":b"{}"})

    downstream = SpyDownstream()
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        downstream, auth, store, canonical_server_origin="https://yuki.example",
        device_pairing=_Pairing(),
    )
    sent = []
    async def receive():
        return {"type":"http.request","body":b"","more_body":False}
    async def send(message):
        sent.append(message)
    asyncio.run(api({
        "type":"http","method":"GET","path":"/v1/devices",
        "headers":authorization_headers,"query_string":b"",
    }, receive, send))
    start = next(item for item in sent if item["type"] == "http.response.start")
    assert start["status"] == 401
    assert downstream.calls == 0

@pytest.mark.parametrize("headers", [
    [(b"x-yuki-signature", b"not-a-signature")],
    [
        (b"authorization", b"Bearer " + b"A" * 43),
        (b"x-yuki-signature", b"A" * 86),
        (b"x-yuki-signature", b"B" * 86),
    ],
])
def test_incomplete_or_duplicate_device_proof_headers_fail_closed(tmp_path, headers):
    auth, _, store, _, _ = setup(tmp_path)

    class SpyDownstream:
        calls = 0

        async def __call__(self, scope, receive, send):
            self.calls += 1
            await send({"type":"http.response.start","status":200,"headers":[]})
            await send({"type":"http.response.body","body":b"{}"})

    downstream = SpyDownstream()
    api = AuthenticatedOwnerDeviceAuthorizationAPI(
        downstream, auth, store, canonical_server_origin="https://yuki.example",
        device_pairing=_Pairing(),
    )
    sent = []
    async def receive():
        return {"type":"http.request","body":b"","more_body":False}
    async def send(message):
        sent.append(message)
    asyncio.run(api({
        "type":"http","method":"GET","path":"/v1/devices",
        "headers":headers,"query_string":b"",
    }, receive, send))
    start = next(item for item in sent if item["type"] == "http.response.start")
    assert start["status"] == 401
    assert downstream.calls == 0

