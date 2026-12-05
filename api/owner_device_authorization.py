"""Authenticated owner controls and signed remote-device operations.

This adapter exposes owner-session grant management, public device enrollment,
proof-of-possession redemption, credential-free status polling, grant-bound
challenge issuance, and a narrowly allow-listed signed read operation.
Browser-session device inventory requests continue through the wrapped API;
remote bearer-token requests require the owner-grant request proof.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import json
import re

from core.auth import BuiltInAuthService
from core.owner_device_authorization import (
    OwnerDeviceAuthorizationError,
    OwnerDeviceAuthorizationStore,
    normalize_owner_device_server_origin,
)

_MAX_BODY = 4096
_GRANT_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_APPROVE_PATH = "/v1/owner-device/authorizations/approve"
_DENY_PATH = "/v1/owner-device/authorizations/deny"
_GRANTS_PATH = "/v1/owner-device/grants"
_POLL_PATH = "/v1/owner-device/authorizations/poll"
_BEGIN_PATH = "/v1/owner-device/authorizations/begin"
_REDEEM_PATH = "/v1/owner-device/authorizations/redeem"
_CHALLENGE_PATH = "/v1/owner-device/grants/challenge"
_VERIFICATION_PATH = "/device/authorize"
_REMOTE_ROUTE_SCOPES = {("GET", "/v1/devices"): "devices:read"}


class AuthenticatedOwnerDeviceAuthorizationAPI:
    """Add owner-session controls and signed remote-device operations."""

    def __init__(self, app, auth_service: BuiltInAuthService,
                 store: OwnerDeviceAuthorizationStore, *,
                 poll_peer_resolver=None, canonical_server_origin=None, device_pairing=None):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(store, OwnerDeviceAuthorizationStore):
            raise TypeError("store must be an OwnerDeviceAuthorizationStore")
        self.app = app
        self.auth = auth_service
        if poll_peer_resolver is not None and not callable(poll_peer_resolver):
            raise TypeError("poll_peer_resolver must be callable")
        self.store = store
        if canonical_server_origin is not None:
            canonical_server_origin = normalize_owner_device_server_origin(canonical_server_origin)
        self.canonical_server_origin = canonical_server_origin
        self.poll_peer_resolver = poll_peer_resolver
        if device_pairing is not None and not callable(getattr(device_pairing, "list_devices", None)):
            raise TypeError("device_pairing must provide list_devices")
        self.device_pairing = device_pairing

    def _poll_peer_ip(self, scope):
        """Resolve the poll source from the transport peer or trusted deployment hook."""
        if self.poll_peer_resolver is not None:
            peer_ip = self.poll_peer_resolver(scope)
        else:
            client = scope.get("client")
            peer_ip = client[0] if isinstance(client, (tuple, list)) and client else None
        if not isinstance(peer_ip, str):
            raise ValueError("poll_source_unavailable")
        # Canonicalize before the store hashes it. The store repeats validation.
        return ipaddress.ip_address(peer_ip).compressed

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        grant_match = re.fullmatch(r"/v1/owner-device/grants/([A-Za-z0-9_-]{16,64})", path)
        if not (
            (method == "POST" and path in {_APPROVE_PATH, _DENY_PATH, _POLL_PATH, _BEGIN_PATH, _REDEEM_PATH, _CHALLENGE_PATH})
            or (method == "GET" and path in {_GRANTS_PATH, "/v1/devices"})
            or (method == "DELETE" and grant_match is not None)
        ):
            await self.app(scope, receive, send)
            return

        # Enrollment is public but rate-limited before parsing or allocating.
        if method == "POST" and path == _BEGIN_PATH:
            if self.canonical_server_origin is None:
                await self._respond(send, 503, {"error": "device_enrollment_unavailable"})
                return
            try:
                peer_ip = self._poll_peer_ip(scope)
                allowed = await asyncio.to_thread(
                    self.store.allow_begin_source_attempt, peer_ip=peer_ip,
                )
            except Exception:
                await self._respond(send, 503, {"error": "enrollment_source_unavailable"})
                return
            if not allowed:
                await self._respond(send, 429, {"error": "enrollment_rate_limited"},
                                    extra_headers=[(b"retry-after", b"60")])
                return
            content_types = [value for key, value in scope.get("headers", [])
                             if isinstance(key, bytes) and key.lower() == b"content-type"]
            if len(content_types) != 1 or content_types[0].split(b";", 1)[0].strip().lower() != b"application/json":
                await self._respond(send, 415, {"error": "application_json_required"})
                return
            try:
                payload = await self._body(receive)
                if set(payload) != {"client_name", "public_key", "scopes"}:
                    raise ValueError("invalid_request")
                encoded_key = payload["public_key"]
                if not isinstance(encoded_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", encoded_key):
                    raise ValueError("public_key_invalid")
                try:
                    public_key = base64.b64decode(
                        encoded_key + "=",
                        altchars=b"-_", validate=True,
                    )
                except (binascii.Error, ValueError):
                    raise ValueError("public_key_invalid") from None
                if len(public_key) != 32:
                    raise ValueError("public_key_invalid")
                result = await asyncio.to_thread(
                    self.store.begin,
                    server_origin=self.canonical_server_origin,
                    client_name=payload["client_name"],
                    public_key=public_key,
                    requested_scopes=payload["scopes"],
                    verification_uri=self.canonical_server_origin + _VERIFICATION_PATH,
                )
                await self._respond(send, 201, {
                    "transaction_id": result.transaction_id,
                    "device_code": result.device_code,
                    "user_code": result.user_code,
                    "verification_uri": result.verification_uri,
                    "expires_at": result.expires_at,
                    "interval_seconds": result.interval_seconds,
                })
            except (ValueError, TypeError):
                await self._respond(send, 400, {"error": "invalid_request"})
            except Exception:
                await self._respond(send, 503, {"error": "enrollment_unavailable"})
            return

        # Redemption is public, proof-of-possession protected, and one-time.
        if method == "POST" and path == _REDEEM_PATH:
            if self.canonical_server_origin is None:
                await self._respond(send, 503, {"error": "device_redemption_unavailable"})
                return
            try:
                peer_ip = self._poll_peer_ip(scope)
                allowed = await asyncio.to_thread(
                    self.store.allow_begin_source_attempt, peer_ip=peer_ip,
                )
            except Exception:
                await self._respond(send, 503, {"error": "redemption_source_unavailable"})
                return
            if not allowed:
                await self._respond(send, 429, {"error": "redemption_rate_limited"},
                                    extra_headers=[(b"retry-after", b"60")])
                return
            content_types = [value for key, value in scope.get("headers", [])
                             if isinstance(key, bytes) and key.lower() == b"content-type"]
            if len(content_types) != 1 or content_types[0].split(b";", 1)[0].strip().lower() != b"application/json":
                await self._respond(send, 415, {"error": "application_json_required"})
                return
            try:
                payload = await self._body(receive)
                if set(payload) != {"device_code", "signature"}:
                    raise ValueError("invalid_request")
                device_code = payload["device_code"]
                encoded_signature = payload["signature"]
                if not isinstance(device_code, str) or not device_code.isascii() or not 32 <= len(device_code) <= 256:
                    raise ValueError("device_code_invalid")
                if not isinstance(encoded_signature, str) or not re.fullmatch(r"[A-Za-z0-9_-]{86}", encoded_signature):
                    raise ValueError("signature_invalid")
                try:
                    signature = base64.b64decode(
                        encoded_signature + "==", altchars=b"-_", validate=True,
                    )
                except (binascii.Error, ValueError):
                    raise ValueError("signature_invalid") from None
                if len(signature) != 64:
                    raise ValueError("signature_invalid")
                grant = await asyncio.to_thread(
                    self.store.redeem, device_code=device_code, signature=signature,
                )
                await self._respond(send, 200, {
                    "grant_id": grant.grant_id,
                    "access_token": grant.access_token,
                    "server_origin": grant.server_origin,
                    "scopes": list(grant.scopes),
                    "expires_at": grant.expires_at,
                })
            except OwnerDeviceAuthorizationError:
                await self._respond(send, 404, {"error": "authorization_not_available"})
            except (ValueError, TypeError):
                await self._respond(send, 400, {"error": "invalid_request"})
            except Exception:
                await self._respond(send, 503, {"error": "redemption_unavailable"})
            return

        # Challenge issuance proves possession of a live grant token and
        # binds the exact intended request before the device signs it.
        if method == "POST" and path == _CHALLENGE_PATH:
            if self.canonical_server_origin is None:
                await self._respond(send, 503, {"error": "request_challenge_unavailable"})
                return
            content_types = [value for key, value in scope.get("headers", [])
                             if isinstance(key, bytes) and key.lower() == b"content-type"]
            if len(content_types) != 1 or content_types[0].split(b";", 1)[0].strip().lower() != b"application/json":
                await self._respond(send, 415, {"error": "application_json_required"})
                return
            try:
                payload = await self._body(receive)
                if set(payload) != {"access_token", "method", "path", "body", "required_scope"}:
                    raise ValueError("invalid_request")
                encoded_body = payload["body"]
                target_method = payload["method"]
                target_path = payload["path"]
                expected_scope = _REMOTE_ROUTE_SCOPES.get((target_method, target_path))
                if expected_scope is None or payload["required_scope"] != expected_scope:
                    raise ValueError("request_route_not_supported")
                if not isinstance(encoded_body, str) or len(encoded_body) > 2732:
                    raise ValueError("request_body_invalid")
                if encoded_body and not re.fullmatch(r"[A-Za-z0-9_-]+", encoded_body):
                    raise ValueError("request_body_invalid")
                try:
                    target_body = base64.b64decode(
                        encoded_body + "=" * (-len(encoded_body) % 4),
                        altchars=b"-_", validate=True,
                    ) if encoded_body else b""
                except (binascii.Error, ValueError):
                    raise ValueError("request_body_invalid") from None
                if len(target_body) > 2048 or (
                    encoded_body and base64.urlsafe_b64encode(target_body).decode("ascii").rstrip("=") != encoded_body
                ):
                    raise ValueError("request_body_invalid")
                challenge = await asyncio.to_thread(
                    self.store.issue_request_challenge,
                    access_token=payload["access_token"],
                    server_origin=self.canonical_server_origin,
                    method=payload["method"], path=payload["path"],
                    body=target_body, required_scope=payload["required_scope"],
                )
                await self._respond(send, 200, {
                    "challenge_id": challenge.challenge_id,
                    "nonce": challenge.nonce,
                    "issued_at": challenge.issued_at,
                    "expires_at": challenge.expires_at,
                })
            except OwnerDeviceAuthorizationError as exc:
                if str(exc) == "request_challenge_rate_limited":
                    await self._respond(
                        send, 429, {"error": "request_challenge_rate_limited"},
                        extra_headers=[(b"retry-after", b"60")],
                    )
                else:
                    await self._respond(send, 404, {"error": "authorization_not_available"})
            except (ValueError, TypeError):
                await self._respond(send, 400, {"error": "invalid_request"})
            except Exception:
                await self._respond(send, 503, {"error": "request_challenge_unavailable"})
            return

        # A first remote-device operation is deliberately read-only. Its scope
        # is selected by this server-owned route registry, never by the client.
        if method == "GET" and path == "/v1/devices":
            # Preserve the existing browser-session inventory API. Only
            # bearer-token requests enter the remote owner-grant protocol.
            authorization_headers = [
                value for key, value in scope.get("headers", [])
                if isinstance(key, bytes) and key.lower() == b"authorization"
            ]
            proof_header_names = {
                b"x-yuki-challenge-id", b"x-yuki-nonce",
                b"x-yuki-issued-at", b"x-yuki-signature",
            }
            has_proof_headers = any(
                isinstance(key, bytes) and key.lower() in proof_header_names
                for key, _ in scope.get("headers", [])
            )
            if not authorization_headers and not has_proof_headers:
                await self.app(scope, receive, send)
                return
            if self.device_pairing is None or self.canonical_server_origin is None:
                await self._respond(send, 503, {"error": "signed_device_operation_unavailable"})
                return
            try:
                headers = scope.get("headers", [])
                def one_header(name):
                    values = [v for k, v in headers if isinstance(k, bytes) and k.lower() == name]
                    if len(values) != 1:
                        raise ValueError("proof_header_invalid")
                    return values[0]
                auth_value = one_header(b"authorization").decode("ascii")
                challenge_id = one_header(b"x-yuki-challenge-id").decode("ascii")
                nonce = one_header(b"x-yuki-nonce").decode("ascii")
                issued_at_text = one_header(b"x-yuki-issued-at").decode("ascii")
                encoded_signature = one_header(b"x-yuki-signature").decode("ascii")
                if not auth_value.startswith("Bearer ") or auth_value.count(" ") != 1:
                    raise ValueError("authorization_header_invalid")
                token = auth_value[7:]
                if (not re.fullmatch(r"[0-9]{1,12}", issued_at_text)
                        or not re.fullmatch(r"[A-Za-z0-9_-]{86}", encoded_signature)
                        or scope.get("query_string", b"") != b""):
                    raise ValueError("proof_header_invalid")
                signature = base64.b64decode(encoded_signature + "==", altchars=b"-_", validate=True)
                if (len(signature) != 64
                        or base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=") != encoded_signature
                        or str(int(issued_at_text)) != issued_at_text):
                    raise ValueError("proof_signature_invalid")
                raw_body = await self._raw_body(receive, max_bytes=0)
                owner_grant = await asyncio.to_thread(
                    self.store.verify_request, access_token=token,
                    challenge_id=challenge_id, nonce=nonce,
                    issued_at=int(issued_at_text), method=method, path=path,
                    body=raw_body, required_scope=_REMOTE_ROUTE_SCOPES[(method, path)],
                    signature=signature,
                )
                devices = await asyncio.to_thread(self.device_pairing.list_devices, owner_grant.owner_id)
                await self._respond(send, 200, {"devices": [{
                    "device_id": item.device_id, "name": item.name,
                    "created_at": item.created_at, "last_seen_at": item.last_seen_at,
                } for item in devices]})
            except OwnerDeviceAuthorizationError:
                await self._respond(send, 401, {"error": "invalid_device_proof"})
            except (ValueError, TypeError, UnicodeError, binascii.Error):
                await self._respond(send, 401, {"error": "invalid_device_proof"})
            except Exception:
                await self._respond(send, 503, {"error": "signed_device_operation_unavailable"})
            return

        # Device polling is intentionally unauthenticated: the device code is
        # a high-entropy capability, but polling never returns credentials.
        if method == "POST" and path == _POLL_PATH:
            # Trust only the ASGI transport peer. Forwarding headers are
            # attacker-controlled unless a separately trusted proxy layer
            # has already normalized them.
            try:
                peer_ip = self._poll_peer_ip(scope)
                allowed = await asyncio.to_thread(
                    self.store.allow_poll_source_attempt, peer_ip=peer_ip,
                )
            except Exception:
                await self._respond(send, 503, {"error": "poll_source_unavailable"})
                return
            if not allowed:
                await self._respond(
                    send, 429, {"error": "poll_rate_limited"},
                    extra_headers=[(b"retry-after", b"60")],
                )
                return
            content_types = [value for key, value in scope.get("headers", [])
                             if isinstance(key, bytes) and key.lower() == b"content-type"]
            if len(content_types) != 1 or content_types[0].split(b";", 1)[0].strip().lower() != b"application/json":
                await self._respond(send, 415, {"error": "application_json_required"})
                return
            try:
                payload = await self._body(receive)
                if set(payload) != {"device_code"}:
                    await self._respond(send, 400, {"error": "invalid_request"})
                    return
                result = await asyncio.to_thread(self.store.poll, device_code=payload["device_code"])
                extra = [(b"retry-after", str(result["interval_seconds"]).encode("ascii"))] if result["status"] == "slow_down" else []
                await self._respond(send, 200, result, extra_headers=extra)
            except OwnerDeviceAuthorizationError:
                await self._respond(send, 404, {"error": "authorization_not_available"})
            except (ValueError, TypeError):
                await self._respond(send, 400, {"error": "invalid_request"})
            return

        user = await self._principal(scope)
        if user is None:
            await self._respond(send, 401, {"error": "authentication_required"})
            return
        try:
            if method in {"POST", "DELETE"}:
                content_types = [value for key, value in scope.get("headers", []) if isinstance(key, bytes) and key.lower() == b"content-type"]
                if len(content_types) != 1 or content_types[0].split(b";", 1)[0].strip().lower() != b"application/json":
                    await self._respond(send, 415, {"error": "application_json_required"})
                    return
            if method == "GET":
                grants = await asyncio.to_thread(
                    self.store.list_grants, authenticated_owner_id=user.user_id,
                )
                await self._respond(send, 200, {"grants": [
                    {
                        "grant_id": item.grant_id,
                        "client_name": item.client_name,
                        "server_origin": item.server_origin,
                        "public_key_fingerprint": item.public_key_fingerprint,
                        "scopes": list(item.scopes),
                        "created_at": item.created_at,
                        "expires_at": item.expires_at,
                        "revoked_at": item.revoked_at,
                    } for item in grants
                ]})
                return

            if method == "DELETE":
                grant_id = grant_match.group(1)
                payload = await self._body(receive)
                if set(payload) != {"confirm"} or payload.get("confirm") is not True:
                    await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                    return
                revoked = await asyncio.to_thread(
                    self.store.revoke, authenticated_owner_id=user.user_id,
                    grant_id=grant_id, confirm=True,
                )
                await self._respond(send, 200, {"revoked": revoked})
                return

            payload = await self._body(receive)
            if method == "POST" and path == _APPROVE_PATH:
                if set(payload) != {"user_code", "scopes", "confirm"} or payload.get("confirm") is not True:
                    await self._respond(send, 400, {"error": "invalid_request"})
                    return
                allowed = await asyncio.to_thread(
                    self.store.allow_owner_code_attempt, authenticated_owner_id=user.user_id,
                )
                if not allowed:
                    await self._respond(send, 429, {"error": "owner_code_rate_limited"},
                                        extra_headers=[(b"retry-after", b"60")])
                    return
                await asyncio.to_thread(
                    self.store.approve, user_code=payload["user_code"],
                    authenticated_owner_id=user.user_id,
                    approved_scopes=payload["scopes"], confirm=True,
                )
                await self._respond(send, 200, {"approved": True})
                return
            if method == "POST" and path == _DENY_PATH:
                if set(payload) != {"user_code", "confirm"} or payload.get("confirm") is not True:
                    await self._respond(send, 400, {"error": "invalid_request"})
                    return
                allowed = await asyncio.to_thread(
                    self.store.allow_owner_code_attempt, authenticated_owner_id=user.user_id,
                )
                if not allowed:
                    await self._respond(send, 429, {"error": "owner_code_rate_limited"},
                                        extra_headers=[(b"retry-after", b"60")])
                    return
                await asyncio.to_thread(
                    self.store.deny, user_code=payload["user_code"],
                    authenticated_owner_id=user.user_id, confirm=True,
                )
                await self._respond(send, 200, {"denied": True})
                return
        except (ValueError, TypeError):
            await self._respond(send, 400, {"error": "invalid_request"})
        except OwnerDeviceAuthorizationError:
            await self._respond(send, 404, {"error": "authorization_not_available"})

    async def _principal(self, scope):
        authorization_values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and isinstance(value, bytes)
            and key.lower() == b"authorization"
        ]
        if len(authorization_values) != 1:
            return None
        authorization = authorization_values[0].decode("latin-1")
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    async def _raw_body(receive, *, max_bytes):
        chunks = bytearray()
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                raise ValueError("client disconnected")
            if event.get("type") != "http.request":
                continue
            chunks.extend(event.get("body", b""))
            if len(chunks) > max_bytes:
                raise ValueError("request body too large")
            if not event.get("more_body", False):
                return bytes(chunks)

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                raise ValueError("client_disconnected")
            if event["type"] != "http.request":
                continue
            chunks.extend(event.get("body", b""))
            if len(chunks) > _MAX_BODY:
                raise ValueError("request_body_too_large")
            if not event.get("more_body", False):
                break
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate_json_key")
                result[key] = value
            return result
        try:
            payload = json.loads(
                chunks.decode("utf-8"),
                object_pairs_hook=unique_object,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError("invalid_json_constant")),
            )
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("invalid_json") from None
        if not isinstance(payload, dict):
            raise ValueError("json_object_required")
        return payload

    @staticmethod
    async def _respond(send, status, payload, *, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({
            "type": "http.response.start", "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
                *(extra_headers or []),
            ],
        })
        await send({"type": "http.response.body", "body": body})
