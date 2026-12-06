"""Authenticated operator endpoint for explicitly invoked recovery cycles."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from automation.gate_first_recovery_scheduler import (
    GateFirstAuthenticatedRecoveryScheduler,
    GateFirstRecoveryAuthorizationError,
)
from core.auth import BuiltInAuthService

_WORKSPACE_ID = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")


class AuthenticatedRecoveryAPI:
    """Expose one bounded recovery action; never accept tenant identity from HTTP."""

    def __init__(
        self,
        app: Any,
        auth_service: BuiltInAuthService,
        scheduler: GateFirstAuthenticatedRecoveryScheduler | None = None,
        *,
        max_tasks: int = 20,
        scan_limit: int = 1000,
        should_stop=None,
        authorize_recovery=None,
    ) -> None:
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if scheduler is not None and not isinstance(
            scheduler, GateFirstAuthenticatedRecoveryScheduler
        ):
            raise TypeError("scheduler must be a GateFirstAuthenticatedRecoveryScheduler")
        if type(max_tasks) is not int or not 1 <= max_tasks <= 100:
            raise ValueError("max_tasks must be an integer from 1 to 100")
        if type(scan_limit) is not int or not 1 <= scan_limit <= 5000:
            raise ValueError("scan_limit must be an integer from 1 to 5000")
        self.app = app
        self.auth = auth_service
        if authorize_recovery is not None and not callable(authorize_recovery):
            raise TypeError("authorize_recovery must be callable")
        self.scheduler = scheduler
        self.authorize_recovery = authorize_recovery
        self.max_tasks = max_tasks
        if should_stop is not None and not callable(should_stop):
            raise TypeError("should_stop must be callable")
        self.scan_limit = scan_limit
        self.should_stop = should_stop

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path") != "/v1/recovery/cycles":
            await self.app(scope, receive, send)
            return
        if scope.get("method", "GET").upper() != "POST":
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        user, token = await self._principal(scope)
        if user is None:
            return await self._respond(
                send, 401, {"error": "authentication_required"}
            )
        if user.role not in {"admin", "operator"}:
            return await self._respond(send, 403, {"error": "operator_required"})
        try:
            payload = await self._body(receive)
        except ValueError:
            return await self._respond(send, 400, {"error": "invalid_request"})
        if set(payload) != {"workspace_id"} or not isinstance(payload.get("workspace_id"), str) or not _WORKSPACE_ID.fullmatch(payload["workspace_id"]):
            return await self._respond(send, 400, {"error": "workspace_selection_required"})
        workspace_id = payload["workspace_id"]
        if self.scheduler is None or self.authorize_recovery is None:
            return await self._respond(
                send, 503, {"error": "recovery_unavailable"}
            )
        try:
            authorized = await asyncio.to_thread(self.authorize_recovery, user, workspace_id)
        except Exception:
            authorized = False
        if authorized is not True:
            return await self._respond(send, 403, {"error": "recovery_not_authorized"})
        try:
            # The resolver revalidates this session and resolves its owner using
            # the host application's trusted mapping. No request owner is used.
            from automation.authenticated_user_recovery_owner_resolver import (
                AuthenticatedRecoveryPrincipal,
            )
            principal = AuthenticatedRecoveryPrincipal(user=user, session_token=token, workspace_id=workspace_id)
            report = await asyncio.to_thread(
                self.scheduler.run_cycle,
                principal=principal,
                max_tasks=self.max_tasks,
                scan_limit=self.scan_limit,
                should_stop=self.should_stop,
            )
        except GateFirstRecoveryAuthorizationError:
            return await self._respond(send, 403, {"error": "recovery_not_authorized"})
        except Exception:
            return await self._respond(send, 503, {"error": "recovery_unavailable"})
        return await self._respond(send, 200, {
            "cycle_id": report.cycle_id,
            "status": report.status,
            "attempted": report.attempted_count,
            "recovered": report.recovered_count,
            "failed": report.failed_count,
            "idle": report.idle,
        })

    async def _principal(self, scope):
        headers = {
            key.lower(): value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and isinstance(value, bytes)
        }
        authorization = headers.get(b"authorization", b"").decode("latin-1")
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None, None
        try:
            user = await asyncio.to_thread(self.auth.resolve_session, token)
        except Exception:
            return None, None
        return user, token if user is not None else None

    @staticmethod
    async def _respond(send, status, payload):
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
            if len(chunks) > 24_000:
                raise ValueError("request body too large")
            if not event.get("more_body", False):
                break
        try:
            value = json.loads(chunks.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("invalid JSON") from None
        if not isinstance(value, dict):
            raise ValueError("JSON body must be an object")
        return value

    def __getattr__(self, name):
        """Preserve access to attributes exposed by any wrapped API layer."""
        current = self.app
        seen = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            try:
                return getattr(current, name)
            except AttributeError:
                current = getattr(current, "app", None)
        raise AttributeError(name)
