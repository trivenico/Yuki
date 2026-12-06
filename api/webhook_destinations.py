"""Authenticated workspace API for verified webhook destination lifecycle."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Callable

from core.auth import BuiltInAuthService
from core.webhook_destination_registry import SQLiteWebhookDestinationRegistry

_WORKSPACE = r"ws-[A-Za-z0-9_-]{20,80}"
_DESTINATION = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"


class AuthenticatedWebhookDestinationAPI:
    """Expose lifecycle controls without returning endpoint paths or secret refs."""

    def __init__(
        self, app: Any, auth_service: BuiltInAuthService,
        registry: SQLiteWebhookDestinationRegistry, *,
        store_secret: Callable[[Any, str, str, str], str],
        delete_secret: Callable[[str], Any],
    ):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(registry, SQLiteWebhookDestinationRegistry):
            raise TypeError("registry must be a SQLiteWebhookDestinationRegistry")
        if not callable(store_secret) or not callable(delete_secret):
            raise TypeError("trusted secret-store callbacks are required")
        self.app, self.auth, self.registry = app, auth_service, registry
        self._store_secret, self._delete_secret = store_secret, delete_secret

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        collection = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/integrations/webhooks", path)
        item = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/integrations/webhooks/((?!audit$){_DESTINATION})", path)
        rotate = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/integrations/webhooks/({_DESTINATION})/rotate-secret", path)
        audit = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/integrations/webhooks/audit", path)
        if not any((collection, item, rotate, audit)):
            await self.app(scope, receive, send)
            return
        try:
            token = self._token(scope)
            if token is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            actor = await asyncio.to_thread(self.auth.resolve_session, token)
            if actor is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            method = scope.get("method", "").upper()
            if collection and method == "GET":
                workspace_id = collection.group(1)
                rows = await asyncio.to_thread(
                    self.registry.list_active, actor=actor, workspace_id=workspace_id,
                )
                return await self._respond(send, 200, {"destinations": [
                    {"destination_id": row.destination_id, "host": row.host,
                     "status": row.status, "created_at": row.created_at,
                     "updated_at": row.updated_at} for row in rows
                ]})
            if item and method == "GET":
                workspace_id, destination_id = item.groups()
                row = await asyncio.to_thread(
                    self.registry.get_active, actor=actor,
                    workspace_id=workspace_id, destination_id=destination_id,
                )
                if row is None:
                    return await self._respond(send, 404, {"error": "destination_not_found"})
                return await self._respond(send, 200, {"destination": {
                    "destination_id": row.destination_id, "host": row.host,
                    "status": row.status, "created_at": row.created_at,
                    "updated_at": row.updated_at,
                }})
            if audit and method == "GET":
                events = await asyncio.to_thread(
                    self.registry.list_audit, actor=actor, workspace_id=audit.group(1),
                )
                return await self._respond(send, 200, {"events": [
                    {"event_id": e.event_id, "actor_id": e.actor_id,
                     "destination_id": e.destination_id, "action": e.action,
                     "created_at": e.created_at} for e in events
                ]})
            if collection and method == "POST":
                workspace_id = collection.group(1)
                payload = await self._body(receive)
                if set(payload) != {"destination_id", "endpoint_url", "secret"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                destination_id, endpoint_url, secret = (
                    payload["destination_id"], payload["endpoint_url"], payload["secret"]
                )
                if (not isinstance(destination_id, str) or not re.fullmatch(_DESTINATION, destination_id)
                        or not isinstance(endpoint_url, str) or len(endpoint_url) > 4096
                        or not isinstance(secret, str) or not 32 <= len(secret) <= 4096):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if not await asyncio.to_thread(
                    self.registry.authorize_action, actor, "integrations:manage", workspace_id,
                ):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                secret_ref = await asyncio.to_thread(
                    self._store_secret, actor, workspace_id, destination_id, secret,
                )
                if not isinstance(secret_ref, str) or not re.fullmatch(_DESTINATION, secret_ref):
                    if isinstance(secret_ref, str):
                        await asyncio.to_thread(self._safe_delete_secret, secret_ref)
                    return await self._respond(send, 503, {"error": "secret_store_unavailable"})
                try:
                    row = await asyncio.to_thread(
                        self.registry.register, actor=actor, workspace_id=workspace_id,
                        destination_id=destination_id, endpoint_url=endpoint_url,
                        secret_ref=secret_ref,
                    )
                except Exception:
                    await asyncio.to_thread(self._safe_delete_secret, secret_ref)
                    raise
                return await self._respond(send, 201, {"destination": {
                    "destination_id": row.destination_id, "host": row.host,
                    "status": row.status, "created_at": row.created_at,
                    "updated_at": row.updated_at,
                }})
            if rotate and method == "POST":
                workspace_id, destination_id = rotate.groups()
                payload = await self._body(receive)
                if set(payload) != {"secret"} or not isinstance(payload["secret"], str) or not 32 <= len(payload["secret"]) <= 4096:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if not await asyncio.to_thread(
                    self.registry.authorize_action, actor, "integrations:manage", workspace_id,
                ):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                new_ref = await asyncio.to_thread(
                    self._store_secret, actor, workspace_id, destination_id, payload["secret"],
                )
                if not isinstance(new_ref, str) or not re.fullmatch(_DESTINATION, new_ref):
                    if isinstance(new_ref, str):
                        await asyncio.to_thread(self._safe_delete_secret, new_ref)
                    return await self._respond(send, 503, {"error": "secret_store_unavailable"})
                old_binding = await asyncio.to_thread(
                    self.registry.resolve_for_trusted_delivery,
                    workspace_id=workspace_id, destination_id=destination_id,
                )
                try:
                    row = await asyncio.to_thread(
                        self.registry.rotate_secret, actor=actor, workspace_id=workspace_id,
                        destination_id=destination_id, new_secret_ref=new_ref,
                    )
                except Exception:
                    await asyncio.to_thread(self._safe_delete_secret, new_ref)
                    raise
                if old_binding is not None and old_binding["secret_id"] != new_ref:
                    await asyncio.to_thread(self._safe_delete_secret, old_binding["secret_id"])
                return await self._respond(send, 200, {"destination": {
                    "destination_id": row.destination_id, "host": row.host,
                    "status": row.status, "updated_at": row.updated_at,
                }})
            if item and method == "DELETE":
                workspace_id, destination_id = item.groups()
                if not await asyncio.to_thread(
                    self.registry.authorize_action, actor, "integrations:manage", workspace_id,
                ):
                    return await self._respond(send, 403, {"error": "workspace_action_denied"})
                binding = await asyncio.to_thread(
                    self.registry.resolve_for_trusted_delivery,
                    workspace_id=workspace_id, destination_id=destination_id,
                )
                disabled = await asyncio.to_thread(
                    self.registry.disable, actor=actor,
                    workspace_id=workspace_id, destination_id=destination_id,
                )
                if disabled and binding is not None:
                    await asyncio.to_thread(self._safe_delete_secret, binding["secret_id"])
                return await self._respond(send, 200, {"disabled": disabled})
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "workspace_action_denied"})
        except ValueError:
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 409, {"error": "webhook_destination_operation_failed"})

    def _safe_delete_secret(self, secret_ref):
        try:
            self._delete_secret(secret_ref)
        except Exception:
            # The endpoint is already disabled/rotated. Host secret-store cleanup
            # failures must be handled by secret-store lifecycle reconciliation.
            return False
        return True

    @staticmethod
    def _token(scope):
        values = [v for k, v in scope.get("headers", [])
                  if isinstance(k, bytes) and k.lower() == b"authorization" and isinstance(v, bytes)]
        if len(values) != 1:
            return None
        scheme, sep, token = values[0].decode("latin-1").partition(" ")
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
            (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
