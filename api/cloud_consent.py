"""Authenticated owner API for short-lived cloud export consent grants.

The host supplies the grant service only after composing a trusted approval
verifier and durable audit sink. This API never accepts a boolean as consent.
"""
from __future__ import annotations

import asyncio
import json
import re

from core.authorization import AuthorizationRequest
from core.cloud_consent_approval import SQLiteOwnerApprovalReferenceStore
from core.cloud_consent_store import (
    CloudConsentGrantService,
    CloudConsentRevocationAuditPending,
)
from core.production_security import ProductionSecurityContext

_MAX_BODY = 8_192


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate_json_key")
        value[key] = item
    return value


def _reject_json_constant(value):
    raise ValueError("non_standard_json_constant")


class _RequestBodyTooLarge(Exception):
    """Request body exceeded the cloud-consent endpoint's hard limit."""



class AuthenticatedCloudConsentAPI:
    """Issue and revoke request-bound grants for the authenticated human owner."""

    def __init__(self, app, auth_service, grant_service: CloudConsentGrantService,
                 production_security: ProductionSecurityContext,
                 approval_store: SQLiteOwnerApprovalReferenceStore | None = None):
        if not isinstance(grant_service, CloudConsentGrantService):
            raise TypeError("cloud_consent_grant_service_required")
        if not isinstance(production_security, ProductionSecurityContext):
            raise TypeError("trusted_production_security_context_required")
        self.app = app
        self.auth = auth_service
        self.grants = grant_service
        self.security = production_security
        if approval_store is not None and not isinstance(
            approval_store, SQLiteOwnerApprovalReferenceStore
        ):
            raise TypeError("trusted_owner_approval_store_required")
        self.approvals = approval_store

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path") not in {
            "/v1/cloud-consent/approvals",
            "/v1/cloud-consent/grants", "/v1/cloud-consent/grants/revoke",
        }:
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        if method != "POST":
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        try:
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            # Recheck the independently anchored production audit chain for
            # every grant mutation; constructor-time validation alone is stale.
            await asyncio.to_thread(self.security.verify_audit_integrity)
            principal = self.security.require_actor(user.user_id)
            if principal.kind != "human":
                return await self._respond(send, 403, {"error": "human_owner_required"})
            payload = await self._body(receive)
            if path == "/v1/cloud-consent/approvals":
                if self.approvals is None:
                    return await self._respond(send, 503, {"error": "owner_approval_unavailable"})
                required = {"task_id", "classification", "prompt_digest", "destination_digest"}
                if not required.issubset(payload) or set(payload) - required - {"ttl_seconds"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if not all(isinstance(payload.get(key), str) for key in required):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                ttl = payload.get("ttl_seconds", 300)
                if type(ttl) is not int or not 1 <= ttl <= 900:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if payload["classification"] != "public":
                    return await self._respond(send, 403, {"error": "public_data_only"})
                if not re.fullmatch(r"[0-9a-f]{64}", payload["prompt_digest"]) or not re.fullmatch(
                    r"[0-9a-f]{64}", payload["destination_digest"]
                ):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                resource = (
                    "cloud:class:public:provider-sha256:" + payload["destination_digest"]
                    + ":prompt-sha256:" + payload["prompt_digest"]
                )
                await asyncio.to_thread(
                    self.security.authorization_gateway.require,
                    AuthorizationRequest(
                        principal=principal,
                        action="provider:cloud_consent:approve",
                        resource=resource,
                        risk="high",
                        task_id=payload["task_id"],
                        expected_policy_revision=self.security.policy_revision,
                    ),
                )
                reference = await asyncio.to_thread(
                    self.approvals.issue,
                    principal=principal,
                    task_id=payload["task_id"],
                    classification=payload["classification"],
                    prompt_digest=payload["prompt_digest"],
                    destination_digest=payload["destination_digest"],
                    ttl_seconds=ttl,
                )
                return await self._respond(send, 201, {
                    "approval_reference": reference, "expires_in_seconds": ttl,
                })
            if path == "/v1/cloud-consent/grants":
                required = {
                    "task_id", "classification", "prompt_digest",
                    "destination_digest", "approval_reference",
                }
                if not required.issubset(payload) or set(payload) - required - {"ttl_seconds"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if not all(isinstance(payload.get(key), str) for key in required):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                ttl = payload.get("ttl_seconds", 300)
                if type(ttl) is not int or not 1 <= ttl <= 900:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                token = await asyncio.to_thread(
                    self.grants.issue,
                    principal=principal,
                    task_id=payload["task_id"],
                    classification=payload["classification"],
                    prompt_digest=payload["prompt_digest"],
                    destination_digest=payload["destination_digest"],
                    approval_reference=payload["approval_reference"],
                    ttl_seconds=ttl,
                )
                return await self._respond(send, 201, {
                    "grant": token, "expires_in_seconds": ttl,
                })
            if set(payload) != {"grant"} or not isinstance(payload.get("grant"), str):
                return await self._respond(send, 400, {"error": "invalid_request"})
            revoked = await asyncio.to_thread(
                self.grants.revoke, principal=principal, token=payload["grant"],
            )
            if not revoked:
                return await self._respond(send, 409, {"error": "grant_revoke_not_confirmed"})
            return await self._respond(send, 200, {"revoked": True})
        except _RequestBodyTooLarge:
            return await self._respond(send, 413, {"error": "request_body_too_large"})
        except CloudConsentRevocationAuditPending:
            # The store transition already committed. Never tell the owner the
            # grant is still active merely because its completion audit is pending.
            return await self._respond(send, 503, {
                "error": "grant_revoked_audit_pending", "revoked": True,
            })
        except PermissionError:
            return await self._respond(send, 403, {"error": "cloud_consent_denied"})
        except (ValueError, TypeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "cloud_consent_unavailable"})

    async def _user(self, scope):
        authorization_values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes)
            and isinstance(value, bytes)
            and key.lower() == b"authorization"
        ]
        # Multiple Authorization fields have inconsistent handling across
        # proxies and ASGI servers. Reject ambiguity instead of choosing one.
        if len(authorization_values) != 1:
            return None
        authorization = authorization_values[0].decode("latin-1")
        scheme, separator, token = authorization.partition(" ")
        if (
            not separator
            or scheme.lower() != "bearer"
            or not token
            or len(token) > 256
            or not token.isascii()
            or any(character.isspace() for character in token)
            or "," in token
        ):
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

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
                raise _RequestBodyTooLarge("request_body_too_large")
            if not event.get("more_body", False):
                break
        try:
            value = json.loads(
                chunks.decode("utf-8") or "{}",
                object_pairs_hook=_unique_object,
                parse_constant=_reject_json_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("invalid_json") from None
        if not isinstance(value, dict):
            raise ValueError("json_object_required")
        return value

    @staticmethod
    async def _respond(send, status, value):
        body = json.dumps(value, separators=(",", ":")).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"pragma", b"no-cache"),
            ],
        })
        await send({"type": "http.response.body", "body": body, "more_body": False})
