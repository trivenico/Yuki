"""Authenticated owner-scoped account-erasure request/status API.

This API records requests; it does not execute deletion stages. A request is
never represented as completed until separately verified stage adapters do so.
"""
from __future__ import annotations

import json
from typing import Any

from core.account_erasure_ledger import AccountErasureLedger
from core.auth import BuiltInAuthService

_MAX_BODY_BYTES = 4096
_POLICY_VERSION = "account-erasure-api-v1"


class AuthenticatedAccountErasureAPI:
    """Wrap an ASGI app with owner-bound erasure request and status endpoints."""

    def __init__(self, app: Any, auth_service: BuiltInAuthService,
                 ledger: AccountErasureLedger) -> None:
        if not callable(app):
            raise TypeError("app_must_be_asgi_callable")
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service_must_be_builtin_auth_service")
        if not isinstance(ledger, AccountErasureLedger):
            raise TypeError("ledger_must_be_account_erasure_ledger")
        self.app = app
        self.auth = auth_service
        self.ledger = ledger

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        if path not in {"/v1/account/erasure", "/v1/account/erasure/status"}:
            return await self.app(scope, receive, send)
        if path == "/v1/account/erasure/status" and method != "GET":
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        if path == "/v1/account/erasure" and method != "POST":
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        user = await self._principal(scope)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        try:
            if path == "/v1/account/erasure/status":
                tombstoned = await __import__("asyncio").to_thread(
                    self.ledger.is_owner_erasure_tombstoned, owner_id=user.user_id,
                )
                requests = await __import__("asyncio").to_thread(
                    self.ledger.list_owner_requests, owner_id=user.user_id, limit=20,
                )
                return await self._respond(send, 200, {
                    "erasure_requested": tombstoned,
                    "account_access": "blocked" if tombstoned else "active",
                    "requests": requests,
                    "deletion_complete": any(item["status"] == "completed" for item in requests),
                })
            payload = await self._body(receive)
            if (set(payload) != {"confirm", "idempotency_key"}
                    or payload.get("confirm") is not True
                    or not isinstance(payload.get("idempotency_key"), str)
                    or not payload["idempotency_key"].strip()
                    or len(payload["idempotency_key"]) > 200):
                return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
            request = await __import__("asyncio").to_thread(
                self.ledger.create_request,
                owner_id=user.user_id,
                idempotency_key=payload["idempotency_key"],
                actor_id=user.user_id,
                policy_version=_POLICY_VERSION,
            )
            return await self._respond(send, 202, {
                "request": request,
                "deletion_complete": request["status"] == "completed",
                "message": "Request recorded. Deletion is pending verified erasure stages.",
            })
        except Exception:
            return await self._respond(send, 503, {"error": "account_erasure_temporarily_unavailable"})

    async def _principal(self, scope):
        headers = {
            key.lower(): value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and isinstance(value, bytes)
        }
        raw = headers.get(b"authorization", b"").decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if (not separator or scheme.lower() != "bearer" or not token
                or len(token) > 256 or any(ch.isspace() for ch in token)):
            return None
        try:
            return await __import__("asyncio").to_thread(self.auth.resolve_session, token)
        except Exception:
            return None

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                raise ValueError("client_disconnected")
            if event.get("type") != "http.request":
                continue
            chunks.extend(event.get("body", b""))
            if len(chunks) > _MAX_BODY_BYTES:
                raise ValueError("request_too_large")
            if not event.get("more_body", False):
                break
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate_json_key")
                result[key] = value
            return result
        value = json.loads(
            chunks.decode("utf-8") or "{}",
            object_pairs_hook=unique_object,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("invalid_json_constant")),
        )
        if not isinstance(value, dict):
            raise ValueError("json_object_required")
        return value

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ],
        })
        await send({"type": "http.response.body", "body": body})
