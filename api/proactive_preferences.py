"""Authenticated, owner-scoped controls for proactive notification consent.

The owner is derived exclusively from the verified bearer session. No
scheduler or delivery transport is started by this API.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from api.request_body import RequestBodyTooLarge, read_json_object
from core.auth import BuiltInAuthService
from core.http_auth import bearer_token_from_scope
from core.proactive_preferences import ProactiveNotificationPreferences

_MAX_BODY_BYTES = 2_000


class AuthenticatedProactivePreferencesAPI:
    """ASGI wrapper for explicit per-owner notification opt-in."""

    def __init__(
        self, app: Any, auth_service: BuiltInAuthService,
        preferences: ProactiveNotificationPreferences,
    ) -> None:
        if not callable(app):
            raise TypeError("app must be callable")
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(preferences, ProactiveNotificationPreferences):
            raise TypeError("preferences must be ProactiveNotificationPreferences")
        self.app = app
        self.auth = auth_service
        self.preferences = preferences

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            raise RuntimeError("AuthenticatedProactivePreferencesAPI supports HTTP scopes only")
        path = scope.get("path", "/")
        method = scope.get("method", "GET").upper()
        if path != "/v1/proactive/preferences":
            await self.app(scope, receive, send)
            return
        try:
            token = bearer_token_from_scope(scope)
            user = await asyncio.to_thread(self.auth.resolve_session, token) if token else None
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            if method == "GET":
                result = await asyncio.to_thread(
                    self.preferences.get, owner_id=user.user_id,
                )
                return await self._respond(send, 200, result)
            if method == "PUT":
                payload = await read_json_object(receive, _MAX_BODY_BYTES)
                if set(payload) != {"notifications_enabled", "confirm"} or (
                    type(payload.get("notifications_enabled")) is not bool
                    or payload.get("confirm") is not True
                ):
                    return await self._respond(
                        send, 400, {"error": "explicit_notification_consent_required"},
                    )
                result = await asyncio.to_thread(
                    self.preferences.set, owner_id=user.user_id,
                    notifications_enabled=payload["notifications_enabled"],
                )
                return await self._respond(send, 200, result)
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except RequestBodyTooLarge:
            return await self._respond(send, 413, {"error": "request_too_large"})
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "proactive_preferences_unavailable"})

    @staticmethod
    async def _respond(send, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({
            "type": "http.response.start", "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ],
        })
        await send({"type": "http.response.body", "body": body})


__all__ = ["AuthenticatedProactivePreferencesAPI"]
