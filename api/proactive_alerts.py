"""Authenticated owner-scoped proactive alert lifecycle API.

The owner and audit actor are always derived from the verified session.
This API is deliberately read/lifecycle-only: it never schedules work or
sends notifications.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from api.request_body import RequestBodyTooLarge, read_json_object
from core.auth import BuiltInAuthService
from core.http_auth import bearer_token_from_scope
from core.proactive_alerts import ProactiveAlertStore

_MAX_BODY_BYTES = 2_000
_ALERT_ACTION = re.compile(r"/v1/proactive/alerts/([a-f0-9]{64})/(acknowledge|resolve)\Z")


class AuthenticatedProactiveAlertsAPI:
    """ASGI wrapper for authenticated alert listing and explicit transitions."""

    def __init__(self, app: Any, auth_service: BuiltInAuthService, alerts: ProactiveAlertStore):
        if not callable(app):
            raise TypeError("app must be callable")
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(alerts, ProactiveAlertStore):
            raise TypeError("alerts must be a ProactiveAlertStore")
        self.app = app
        self.auth = auth_service
        self.alerts = alerts

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            raise RuntimeError("AuthenticatedProactiveAlertsAPI supports HTTP scopes only")
        path = scope.get("path", "/")
        method = scope.get("method", "GET").upper()
        action_match = _ALERT_ACTION.fullmatch(path)
        if path != "/v1/proactive/alerts" and action_match is None:
            await self.app(scope, receive, send)
            return
        try:
            token = bearer_token_from_scope(scope)
            user = await asyncio.to_thread(self.auth.resolve_session, token) if token else None
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            if path == "/v1/proactive/alerts":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                rows = await asyncio.to_thread(
                    self.alerts.recent, owner_id=user.user_id, limit=100,
                )
                return await self._respond(send, 200, {"alerts": rows})
            if method != "POST":
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            payload = await read_json_object(receive, _MAX_BODY_BYTES)
            if (
                set(payload) != {"expected_version"}
                or type(payload.get("expected_version")) is not int
                or payload["expected_version"] < 1
            ):
                return await self._respond(send, 400, {"error": "invalid_request"})
            transition = (
                self.alerts.acknowledge
                if action_match.group(2) == "acknowledge"
                else self.alerts.resolve
            )
            try:
                result = await asyncio.to_thread(
                    transition,
                    owner_id=user.user_id,
                    alert_id=action_match.group(1),
                    actor_id=user.user_id,
                    expected_version=payload["expected_version"],
                )
            except KeyError:
                return await self._respond(send, 404, {"error": "alert_not_found"})
            except ValueError:
                return await self._respond(send, 409, {"error": "alert_transition_conflict"})
            return await self._respond(send, 200, {"alert": result})
        except RequestBodyTooLarge:
            return await self._respond(send, 413, {"error": "request_too_large"})
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "proactive_alerts_unavailable"})

    @staticmethod
    async def _respond(send, status, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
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


__all__ = ["AuthenticatedProactiveAlertsAPI"]
