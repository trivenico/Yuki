"""Authenticated workspace OAuth consent and connection management API."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from core.auth import BuiltInAuthService
from core.workspace_oauth_lifecycle import WorkspaceOAuthLifecycleService
from core.workspace_oauth_registry import SQLiteWorkspaceOAuthRegistry

_WORKSPACE = r"ws-[A-Za-z0-9_-]{20,80}"
_PROVIDER = r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}"
_PREFIX = "/v1/workspaces"


class AuthenticatedWorkspaceOAuthAPI:
    """Expose safe metadata and explicit consent under a live authenticated session."""

    def __init__(self, app: Any, auth_service: BuiltInAuthService,
                 registry: SQLiteWorkspaceOAuthRegistry,
                 lifecycle: WorkspaceOAuthLifecycleService):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(registry, SQLiteWorkspaceOAuthRegistry):
            raise TypeError("workspace OAuth registry is required")
        if not isinstance(lifecycle, WorkspaceOAuthLifecycleService):
            raise TypeError("workspace OAuth lifecycle service is required")
        self.app, self.auth, self.registry, self.lifecycle = app, auth_service, registry, lifecycle

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        match = re.fullmatch(
            _PREFIX + r"/(" + _WORKSPACE + r")/integrations/oauth/(consents|connections)(?:/(" + _PROVIDER + r")/(" + _PROVIDER + r"))?",
            path,
        )
        if match is None:
            await self.app(scope, receive, send)
            return
        workspace_id, resource, provider_id, account_id = match.groups()
        method = scope.get("method", "GET").upper()
        try:
            token = self._session_token(scope)
            if token is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            user = await asyncio.to_thread(self.auth.resolve_session, token)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

            if resource == "consents" and method == "POST" and provider_id is None:
                payload = await self._body(receive)
                if (set(payload) != {"provider_id", "account_id", "scopes"}
                        or not isinstance(payload["provider_id"], str)
                        or not isinstance(payload["account_id"], str)
                        or not isinstance(payload["scopes"], list)):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                await asyncio.to_thread(
                    self.registry.grant_consent, actor=user, actor_id=user.user_id,
                    workspace_id=workspace_id, provider_id=payload["provider_id"],
                    account_id=payload["account_id"], scopes=payload["scopes"],
                )
                return await self._respond(send, 201, {"consent_granted": True})

            if resource == "connections" and method == "GET" and provider_id is None:
                records = await asyncio.to_thread(
                    self.registry.list_for_member, actor=user, workspace_id=workspace_id,
                )
                return await self._respond(send, 200, {"connections": [
                    {"provider_id": item.provider_id, "account_id": item.account_id,
                     "scopes": list(item.scopes), "connected_at": item.connected_at}
                    for item in records
                ]})

            if resource == "connections" and method == "DELETE" and provider_id is not None:
                result = await asyncio.to_thread(
                    self.lifecycle.disconnect, actor=user, actor_id=user.user_id,
                    workspace_id=workspace_id, provider_id=provider_id, account_id=account_id,
                )
                return await self._respond(send, 200, {
                    "credential_deleted": result.credential_deleted,
                    "consent_revoked": result.consent_revoked,
                    "provider_revocation_attempted": result.provider_revocation_attempted,
                    "provider_revoked": result.provider_revoked,
                })

            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "workspace_action_denied"})
        except ValueError:
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "workspace_oauth_unavailable"})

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
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
