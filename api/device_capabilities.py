"""Authenticated owner API for narrowly scoped paired-device capability grants.

The API never accepts an owner or actor identity from request JSON. It derives
both from the authenticated session and delegates the reviewed-capability
allowlist decision to DeviceCapabilityGrantStore.
"""
from __future__ import annotations

import asyncio
import json
import re

from core.device_capability_grants import DeviceCapabilityGrantStore

_PREFIX = "/v1/device-capabilities"
_GRANT_ID = re.compile(r"^[0-9a-f]{32}$")
_MAX_BODY = 8_192


class AuthenticatedDeviceCapabilityAPI:
    """Expose owner-only grant, list, audit and revoke operations."""

    def __init__(self, app, auth_service, grants: DeviceCapabilityGrantStore):
        if not isinstance(grants, DeviceCapabilityGrantStore):
            raise TypeError("grants must be a DeviceCapabilityGrantStore")
        self.app = app
        self.auth = auth_service
        self.grants = grants

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") != "http" or not (
            path == _PREFIX or path.startswith(_PREFIX + "/")
        ):
            await self.app(scope, receive, send)
            return
        token = self._bearer(scope)
        if token is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        user = await asyncio.to_thread(self.auth.resolve_session, token)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        owner_id = user.user_id
        method, path = scope.get("method", "GET").upper(), scope.get("path", "")

        try:
            if path == _PREFIX and method == "GET":
                rows = await asyncio.to_thread(self.grants.list_grants, owner_id)
                return await self._respond(send, 200, {"grants": rows})
            if path == _PREFIX + "/audit" and method == "GET":
                rows = await asyncio.to_thread(self.grants.audit_events, owner_id)
                return await self._respond(send, 200, {"events": rows})
            if path == _PREFIX and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"device_id", "capability", "expires_in_seconds"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                grant = await asyncio.to_thread(
                    self.grants.grant,
                    owner_id,
                    payload["device_id"],
                    payload["capability"],
                    actor_id=owner_id,
                    expires_in_seconds=payload["expires_in_seconds"],
                )
                return await self._respond(send, 201, {"grant": grant})
            match = re.fullmatch(_PREFIX + r"/([0-9a-f]{32})/revoke", path)
            if match and method == "POST":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                revoked = await asyncio.to_thread(
                    self.grants.revoke, owner_id, match.group(1), actor_id=owner_id
                )
                return await self._respond(
                    send, 200 if revoked else 404,
                    {"revoked": True} if revoked else {"error": "not_found"},
                )
            return await self._respond(send, 404, {"error": "not_found"})
        except PermissionError as exc:
            code = str(exc)
            if code == "capability_not_in_reviewed_allowlist":
                return await self._respond(send, 403, {"error": "capability_not_approved"})
            if code == "device_not_active_or_not_owned":
                return await self._respond(send, 404, {"error": "device_not_found"})
            return await self._respond(send, 403, {"error": "operation_not_authorized"})
        except (ValueError, TypeError, KeyError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    def _bearer(scope):
        headers = {key.lower(): value for key, value in scope.get("headers", [])
                   if isinstance(key, bytes) and isinstance(value, bytes)}
        raw = headers.get(b"authorization", b"").decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if (
            not separator or scheme.lower() != "bearer" or not token
            or len(token) > 256 or any(character.isspace() for character in token)
        ):
            return None
        return token

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                raise ValueError("client disconnected")
            if event.get("type") != "http.request":
                continue
            chunks.extend(event.get("body", b""))
            if len(chunks) > _MAX_BODY:
                raise ValueError("request body too large")
            if not event.get("more_body", False):
                break
        def unique_object(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("duplicate JSON object key")
                value[key] = item
            return value

        def reject_constant(value):
            raise ValueError("non-standard JSON constant")

        value = json.loads(
            chunks.decode("utf-8") or "{}",
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
        )
        if not isinstance(value, dict):
            raise ValueError("request body must be an object")
        return value

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
