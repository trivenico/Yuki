from __future__ import annotations

import asyncio
import json

import pytest

cryptography = pytest.importorskip("cryptography.hazmat.primitives.serialization")
ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")

from api.owner_device_authorization import AuthenticatedOwnerDeviceAuthorizationAPI
from core.auth import SingleOwnerAuthService
from core.owner_device_authorization import OwnerDeviceAuthorizationStore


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
        "headers": headers, "query_string": b"",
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
    return auth, token, store, pending


def test_owner_approval_requires_authenticated_session_and_explicit_confirmation(tmp_path):
    _, token, store, pending = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), _auth_for(token, tmp_path), store)
    status, body = request(api, "/v1/owner-device/authorizations/approve", method="POST",
                            payload={"user_code": pending.user_code, "scopes": ["devices:read"], "confirm": True})
    assert status == 401
    status, body = request(api, "/v1/owner-device/authorizations/approve", method="POST", token=token,
                            payload={"user_code": pending.user_code, "scopes": ["devices:read"], "confirm": False})
    assert status == 400
    assert store.list_grants(authenticated_owner_id="owner") == ()


def _auth_for(token, tmp_path):
    auth = SingleOwnerAuthService(str(tmp_path / "auth.sqlite3"), password_iterations=100_000)
    auth.bootstrap_owner("owner", "a-long-test-password")
    return auth


def test_owner_approval_and_grant_inventory_use_allowlisted_projection(tmp_path):
    auth, token, store, pending = setup(tmp_path)
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), auth, store)
    status, body = request(api, "/v1/owner-device/authorizations/approve", method="POST", token=token,
                            payload={"user_code": pending.user_code, "scopes": ["devices:read"], "confirm": True})
    assert status == 200 and body == {"approved": True}
    status, body = request(api, "/v1/owner-device/grants", token=token)
    assert status == 200 and body == {"grants": []}


def test_owner_code_is_not_approved_for_another_owner_session(tmp_path):
    auth, token, store, pending = setup(tmp_path)
    other = SingleOwnerAuthService(str(tmp_path / "other-auth.sqlite3"), password_iterations=100_000)
    other.bootstrap_owner("other", "another-long-password")
    other_token = other.authenticate("other", "another-long-password").token
    api = AuthenticatedOwnerDeviceAuthorizationAPI(Downstream(), other, store)
    status, _ = request(api, "/v1/owner-device/authorizations/approve", method="POST", token=other_token,
                         payload={"user_code": pending.user_code, "scopes": ["devices:read"], "confirm": True})
    assert status == 404
    assert store.list_grants(authenticated_owner_id="owner") == ()
