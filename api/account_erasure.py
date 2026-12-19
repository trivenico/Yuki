"""Authenticated owner-scoped account-erasure request/status API.

This API records requests and performs only the first local sign-in/session
revocation stage. Remaining deletion stages require separately verified
adapters; a request is never represented as completed prematurely.
"""
from __future__ import annotations

import json
import asyncio
import hashlib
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

    def __getattr__(self, name: str) -> Any:
        """Preserve introspection of the wrapped API stack for runtime tooling."""
        return getattr(self.app, name)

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
        headers = {
            key.lower(): value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and isinstance(value, bytes)
        }
        if user is None and path == "/v1/account/erasure/status":
            recovery_token = headers.get(b"x-yuki-erasure-recovery", b"").decode("latin-1")
            if not self._valid_recovery_token(recovery_token):
                return await self._respond(send, 401, {"error": "authentication_required"})
            recovery_hash = hashlib.sha256(recovery_token.encode("ascii")).hexdigest()
            requests = await asyncio.to_thread(
                self.ledger.list_recovery_requests,
                recovery_token_hash=recovery_hash, limit=20,
            )
            if not requests:
                return await self._respond(send, 401, {"error": "authentication_required"})
            return await self._respond(send, 200, {
                "erasure_requested": True,
                "account_access": "blocked",
                "requests": requests,
                "deletion_complete": bool(requests and requests[0]["status"] == "completed"),
            })
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        try:
            if path == "/v1/account/erasure/status":
                tombstoned = await asyncio.to_thread(
                    self.ledger.is_owner_erasure_tombstoned, owner_id=user.user_id,
                )
                requests = await asyncio.to_thread(
                    self.ledger.list_owner_requests, owner_id=user.user_id, limit=20,
                )
                return await self._respond(send, 200, {
                    "erasure_requested": tombstoned,
                    "account_access": "blocked" if tombstoned else "active",
                    "requests": requests,
                    "deletion_complete": bool(requests and requests[0]["status"] == "completed"),
                })
            try:
                payload = await self._body(receive)
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                return await self._respond(send, 400, {"error": "invalid_request"})
            recovery_token = payload.get("recovery_token")
            if (set(payload) != {"confirm", "idempotency_key", "recovery_token"}
                    or payload.get("confirm") is not True
                    or not self._valid_recovery_token(recovery_token)
                    or not isinstance(payload.get("idempotency_key"), str)
                    or not payload["idempotency_key"].strip()
                    or len(payload["idempotency_key"]) > 200
                    or any(ord(char) < 32 for char in payload["idempotency_key"])):
                return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
            request = await asyncio.to_thread(
                self.ledger.create_request,
                owner_id=user.user_id,
                idempotency_key=payload["idempotency_key"],
                actor_id=user.user_id,
                policy_version=_POLICY_VERSION,
                recovery_token_hash=hashlib.sha256(recovery_token.encode("ascii")).hexdigest(),
            )
            first_stage = await asyncio.to_thread(
                self.ledger.get_stage, owner_id=user.user_id,
                request_id=request["request_id"], stage_name="session_revocation",
            )
            if first_stage["status"] == "pending":
                claim = await asyncio.to_thread(
                    self.ledger.claim_stage,
                    owner_id=user.user_id, request_id=request["request_id"],
                    stage_name="session_revocation", worker_id="trusted-api-erasure-intake",
                )
                try:
                    receipt = await asyncio.to_thread(
                        self.auth.disable_and_revoke_sessions_for_erasure,
                        user.user_id, request["request_id"],
                    )
                except Exception:
                    # Preserve the adapter failure while releasing the durable
                    # stage lease into a retryable failed state. A ledger failure
                    # must not mask the original adapter exception.
                    try:
                        await asyncio.to_thread(
                            self.ledger.fail_stage,
                            owner_id=user.user_id, request_id=request["request_id"],
                            stage_name="session_revocation",
                            worker_id="trusted-api-erasure-intake",
                            lease_token=claim["lease_token"],
                            reason_code="session_revocation_adapter_error",
                        )
                    except Exception:
                        pass
                    raise
                evidence_ref = receipt.get("evidence_ref") if isinstance(receipt, dict) else None
                receipt_verified = (
                    isinstance(receipt, dict)
                    and receipt.get("owner_found") is True
                    and receipt.get("disabled") is True
                    and receipt.get("verified") is True
                    and receipt.get("remaining_unrevoked_sessions") == 0
                    and isinstance(evidence_ref, str)
                    and evidence_ref.startswith("auth-session-revocation:")
                    and 1 < len(evidence_ref) <= 500
                )
                if not receipt_verified:
                    await asyncio.to_thread(
                        self.ledger.fail_stage,
                        owner_id=user.user_id, request_id=request["request_id"],
                        stage_name="session_revocation", worker_id="trusted-api-erasure-intake",
                        lease_token=claim["lease_token"], reason_code="session_revocation_unverified",
                    )
                    return await self._respond(send, 503, {"error": "account_erasure_temporarily_unavailable"})
                await asyncio.to_thread(
                    self.ledger.complete_stage,
                    owner_id=user.user_id, request_id=request["request_id"],
                    stage_name="session_revocation", worker_id="trusted-api-erasure-intake",
                    lease_token=claim["lease_token"], adapter_version="builtin-auth-session-revocation-v1",
                    evidence_ref=evidence_ref,
                )
            elif first_stage["status"] != "completed":
                return await self._respond(send, 503, {"error": "account_erasure_requires_operator_recovery"})
            request = await asyncio.to_thread(
                self.ledger.get_request, owner_id=user.user_id, request_id=request["request_id"],
            )
            return await self._respond(send, 202, {
                "request": request,
                "deletion_complete": request["status"] == "completed",
                "status_recovery": "Use X-Yuki-Erasure-Recovery with the client-held recovery_token to check status after sign-in is revoked.",
                "message": "Request recorded. Local sign-in and sessions are revoked; remaining deletion stages are pending.",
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
            return await asyncio.to_thread(self.auth.resolve_session, token)
        except Exception:
            return None

    @staticmethod
    def _valid_recovery_token(value):
        return (
            isinstance(value, str) and 32 <= len(value) <= 200
            and value.isascii() and all(33 <= ord(char) <= 126 for char in value)
        )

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
