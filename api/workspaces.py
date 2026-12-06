"""Authenticated workspace and membership administration endpoints."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Callable

from core.auth import BuiltInAuthService
from core.workspace_membership import (
    SQLiteWorkspaceMembershipStore,
    WorkspaceMembershipConflict,
    WorkspaceMembershipDenied,
)

_WORKSPACE_ID = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")
_USER_ID = re.compile(r"^[^\x00-\x20\x7f]{1,200}$")
_PREFIX = "/v1/workspaces"


class AuthenticatedWorkspaceAPI:
    """Workspace routes; all actor identity comes from a live auth session."""

    def __init__(
        self, app: Any, auth_service: BuiltInAuthService,
        membership_store: SQLiteWorkspaceMembershipStore,
        authorize_action: Callable[[Any, str, str | None], bool],
    ) -> None:
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(membership_store, SQLiteWorkspaceMembershipStore):
            raise TypeError("membership_store must be a SQLiteWorkspaceMembershipStore")
        if not callable(authorize_action):
            raise TypeError("trusted authorize_action callback is required")
        self.app = app
        self.auth = auth_service
        self.memberships = membership_store
        self.authorize_action = authorize_action

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        if path != _PREFIX and not path.startswith(_PREFIX + "/"):
            await self.app(scope, receive, send)
            return
        user = await self._user(scope)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        method = scope.get("method", "GET").upper()
        try:
            if path == _PREFIX and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"display_name"} or not isinstance(payload["display_name"], str):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if not await self._authorized(user, "workspace:create", None):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                workspace_id = await asyncio.to_thread(
                    self.memberships.create_workspace, user.user_id, payload["display_name"]
                )
                return await self._respond(send, 201, {"workspace_id": workspace_id})
            if path == _PREFIX + "/me" and method == "GET":
                if not await self._authorized(user, "workspace:members:read", None):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                ids = await asyncio.to_thread(
                    self.memberships.list_active_memberships, user.user_id, user.user_id
                )
                return await self._respond(send, 200, {"workspace_ids": list(ids)})
            audit_match = re.fullmatch(re.escape(_PREFIX) + r"/(ws-[A-Za-z0-9_-]{20,80})/audit", path)
            if audit_match is not None and method == "GET":
                workspace_id = audit_match.group(1)
                if not await self._authorized(user, "workspace:audit:read", workspace_id):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                events = await asyncio.to_thread(
                    self.memberships.list_audit_events, user.user_id, workspace_id
                )
                return await self._respond(send, 200, {"events": list(events)})
            owner_match = re.fullmatch(re.escape(_PREFIX) + r"/(ws-[A-Za-z0-9_-]{20,80})/owner", path)
            if owner_match is not None and method == "POST":
                workspace_id = owner_match.group(1)
                payload = await self._body(receive)
                if set(payload) != {"user_id"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                target = payload["user_id"]
                if not isinstance(target, str) or not _USER_ID.fullmatch(target):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if not await self._authorized(user, "workspace:owner:transfer", workspace_id):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                await asyncio.to_thread(
                    self.memberships.transfer_ownership, user.user_id, workspace_id, target
                )
                return await self._respond(send, 200, {"ownership_transferred": True})
            disable_match = re.fullmatch(re.escape(_PREFIX) + r"/(ws-[A-Za-z0-9_-]{20,80})", path)
            if disable_match is not None and method == "DELETE":
                workspace_id = disable_match.group(1)
                if not await self._authorized(user, "workspace:disable", workspace_id):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                disabled = await asyncio.to_thread(
                    self.memberships.disable_workspace, user.user_id, workspace_id
                )
                return await self._respond(
                    send, 200 if disabled else 404,
                    {"workspace_disabled": True} if disabled else {"error": "not_found"},
                )
            match = re.fullmatch(re.escape(_PREFIX) + r"/(ws-[A-Za-z0-9_-]{20,80})/members(?:/([^/]+))?", path)
            if match is None:
                return await self._respond(send, 404, {"error": "not_found"})
            workspace_id, target_user_id = match.groups()
            if method == "POST" and target_user_id is None:
                payload = await self._body(receive)
                if set(payload) - {"user_id", "role"} or "user_id" not in payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                target = payload["user_id"]
                role = payload.get("role", "member")
                if not isinstance(target, str) or not _USER_ID.fullmatch(target) or role not in {"member", "admin"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                required_action = "workspace:admins:manage" if role == "admin" else "workspace:members:manage"
                if not await self._authorized(user, required_action, workspace_id):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                await asyncio.to_thread(
                    self.memberships.add_member, user.user_id, workspace_id, target, role
                )
                return await self._respond(send, 201, {"membership_created": True})
            if method == "DELETE" and target_user_id is not None:
                if not _USER_ID.fullmatch(target_user_id):
                    return await self._respond(send, 404, {"error": "not_found"})
                if not await self._authorized(user, "workspace:members:manage", workspace_id):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                revoked = await asyncio.to_thread(
                    self.memberships.revoke_member, user.user_id, workspace_id, target_user_id
                )
                return await self._respond(
                    send, 200 if revoked else 404,
                    {"membership_revoked": True} if revoked else {"error": "not_found"},
                )
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except WorkspaceMembershipDenied:
            return await self._respond(send, 403, {"error": "workspace_action_denied"})
        except WorkspaceMembershipConflict:
            return await self._respond(send, 409, {"error": "workspace_conflict"})
        except (ValueError, TypeError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "workspace_service_unavailable"})

    async def _authorized(self, user, action, workspace_id):
        try:
            return await asyncio.to_thread(
                self.authorize_action, user, action, workspace_id
            ) is True
        except Exception:
            return False

    async def _user(self, scope):
        headers = {
            key.lower(): value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and isinstance(value, bytes)
        }
        raw = headers.get(b"authorization", b"").decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        try:
            return await asyncio.to_thread(self.auth.resolve_session, token)
        except Exception:
            return None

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
            if len(chunks) > 4_096:
                raise ValueError("request too large")
            if not event.get("more_body", False):
                break
        value = json.loads(chunks.decode("utf-8") or "{}")
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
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
