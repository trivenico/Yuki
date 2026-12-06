"""Authenticated workspace OAuth authorization initiation and callback API."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from core.auth import BuiltInAuthService
from core.workspace_oauth_authorization import WorkspaceOAuthAuthorizationService
from core.workspace_oauth_registry import (
    SQLiteWorkspaceOAuthRegistry, WorkspaceOAuthConsentRequired,
)

_WORKSPACE = r"ws-[A-Za-z0-9_-]{20,80}"
_ID = r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}"
_PREFIX = "/v1/workspaces"


class AuthenticatedWorkspaceOAuthAuthorizationAPI:
    """Use authenticated session + workspace consent for workspace OAuth flows."""

    def __init__(self, app: Any, auth_service: BuiltInAuthService,
                 registry: SQLiteWorkspaceOAuthRegistry,
                 service_for_workspace_provider: Any):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be BuiltInAuthService")
        if not isinstance(registry, SQLiteWorkspaceOAuthRegistry):
            raise TypeError("workspace OAuth registry is required")
        if not callable(service_for_workspace_provider):
            raise TypeError("trusted workspace OAuth service resolver is required")
        self.app, self.auth, self.registry = app, auth_service, registry
        self._resolve = service_for_workspace_provider

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        match = re.fullmatch(
            _PREFIX + r"/(" + _WORKSPACE + r")/integrations/oauth/providers/(" +
            _ID + r")/(" + _ID + r")/(authorize|callback)",
            scope.get("path", ""),
        )
        if match is None:
            await self.app(scope, receive, send)
            return
        workspace_id, provider_id, account_id, action = match.groups()
        if scope.get("method", "").upper() != "POST":
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        try:
            token = self._session_token(scope)
            if token is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            user = await asyncio.to_thread(self.auth.resolve_session, token)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            service = await asyncio.to_thread(
                self._resolve, user, workspace_id, provider_id, account_id,
            )
            if not isinstance(service, WorkspaceOAuthAuthorizationService):
                return await self._respond(send, 404, {"error": "provider_not_configured"})
            if (service.provider_id != provider_id or service.account_id != account_id
                    or service.vault.workspace_id != workspace_id
                    or getattr(service.vault.actor, "user_id", None) != user.user_id):
                return await self._respond(send, 404, {"error": "provider_not_configured"})
            if not await asyncio.to_thread(
                self.registry.has_active_consent, actor=user, workspace_id=workspace_id,
                provider_id=provider_id, account_id=account_id, scopes=service.scopes,
            ):
                return await self._respond(send, 403, {"error": "active_consent_required"})

            if action == "authorize":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(service.begin, session_id=token)
                if (not isinstance(result, dict)
                        or not isinstance(result.get("authorization_url"), str)
                        or len(result["authorization_url"]) > 8192
                        or type(result.get("expires_at")) is not int):
                    return await self._respond(send, 502, {"error": "authorization_start_failed"})
                return await self._respond(send, 200, {
                    "authorization_url": result["authorization_url"],
                    "expires_at": result["expires_at"],
                })

            payload = await self._body(receive)
            if set(payload) != {"callback_url"} or not isinstance(payload["callback_url"], str):
                return await self._respond(send, 400, {"error": "invalid_request"})
            result = await asyncio.to_thread(
                service.complete, session_id=token, callback_url=payload["callback_url"],
            )
            if (not isinstance(result, dict) or result.get("provider_id") != provider_id
                    or result.get("account_id") != account_id
                    or not isinstance(result.get("scopes"), (tuple, list))
                    or type(result.get("credential_version")) is not int
                    or result["credential_version"] < 1):
                return await self._respond(send, 502, {"error": "authorization_completion_failed"})
            try:
                record = await asyncio.to_thread(
                    self.registry.register, actor=user, actor_id=user.user_id,
                    workspace_id=workspace_id, provider_id=provider_id,
                    account_id=account_id, scopes=tuple(result["scopes"]),
                )
            except Exception:
                try:
                    removed = await asyncio.to_thread(
                        service.discard_unregistered_grant, account_id=account_id,
                        credential_version=result["credential_version"],
                    )
                except Exception:
                    removed = False
                return await self._respond(send, 503, {
                    "error": "connection_registration_failed" if removed
                    else "connection_recovery_required",
                })
            return await self._respond(send, 200, {
                "connected": True, "provider_id": record.provider_id,
                "account_id": record.account_id, "scopes": list(record.scopes),
                "connected_at": record.connected_at,
            })
        except PermissionError:
            return await self._respond(send, 403, {"error": "workspace_action_denied"})
        except ValueError:
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 400, {"error": "authorization_rejected"})

    @staticmethod
    def _session_token(scope):
        values = [v for k, v in scope.get("headers", [])
                  if isinstance(k, bytes) and k.lower() == b"authorization" and isinstance(v, bytes)]
        if len(values) != 1:
            return None
        raw = values[0].decode("latin-1")
        scheme, sep, token = raw.partition(" ")
        return token if sep and scheme.lower() == "bearer" and 20 <= len(token) <= 256 else None

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                raise ValueError("invalid_body")
            chunks.extend(message.get("body", b""))
            if len(chunks) > 8192:
                raise ValueError("body_too_large")
            if not message.get("more_body", False):
                break
        value = json.loads(chunks.decode("utf-8")) if chunks else {}
        if not isinstance(value, dict):
            raise ValueError("invalid_body")
        return value

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, separators=(",", ":")).encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
