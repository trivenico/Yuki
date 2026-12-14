"""Authenticated read-only operations API for specialist tool audit evidence."""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from urllib.parse import parse_qs

from automation.specialist_tool_audit import SpecialistToolAuditStore

_PREFIX = "/v1/specialist-tool-audit"
_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


class AuthenticatedSpecialistToolAuditAPI:
    """Expose bounded audit history, correlation traces, integrity and capacity."""

    def __init__(self, app, auth_service, audit_store: SpecialistToolAuditStore):
        if not isinstance(audit_store, SpecialistToolAuditStore):
            raise TypeError("specialist_tool_audit_store_invalid")
        self.app, self.auth, self.audit_store = app, auth_service, audit_store

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") != "http" or not (
            path == _PREFIX or path.startswith(_PREFIX + "/")
        ):
            await self.app(scope, receive, send)
            return
        try:
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            if not self._has(user, "agents:read") and not self._has(user, "agents:manage"):
                return await self._respond(send, 403, {"error": "forbidden"})
            if scope.get("method", "GET").upper() != "GET":
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if path == _PREFIX:
                query = self._query(scope, {"after_sequence", "limit", "agent_id", "correlation_id"})
                if query is None:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                after = self._integer(query, "after_sequence", 0, 0, 2**63 - 1)
                limit = self._integer(query, "limit", 100, 1, 200)
                agent_id = query.get("agent_id", [None])[0]
                correlation_id = query.get("correlation_id", [None])[0]
                events = await asyncio.to_thread(
                    self.audit_store.list_events, after_sequence=after, limit=limit,
                    agent_id=agent_id, correlation_id=correlation_id,
                )
                status = await asyncio.to_thread(self.audit_store.get_status)
                return await self._respond(send, 200, {
                    "events": list(events), "capacity": status,
                })
            if path == _PREFIX + "/metrics":
                query = self._query(scope, {"window_seconds", "sample_limit"})
                if query is None:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                metrics = await asyncio.to_thread(
                    self.audit_store.get_reliability_metrics,
                    window_seconds=self._integer(query, "window_seconds", 86_400, 60, 604_800),
                    sample_limit=self._integer(query, "sample_limit", 5_000, 1, 5_000),
                )
                return await self._respond(send, 200, {"metrics": metrics})
            if path == _PREFIX + "/trends":
                query = self._query(scope, {"days", "minimum_terminal_events"})
                if query is None:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                trends = await asyncio.to_thread(
                    self.audit_store.get_reliability_trends,
                    days=self._integer(query, "days", 7, 2, 30),
                    minimum_terminal_events=self._integer(query, "minimum_terminal_events", 5, 3, 100),
                )
                return await self._respond(send, 200, {"trends": trends})
            if path == _PREFIX + "/status":
                status = await asyncio.to_thread(self.audit_store.get_status)
                return await self._respond(send, 200, {"capacity": status})
            if path == _PREFIX + "/integrity":
                result = await asyncio.to_thread(self.audit_store.verify_integrity)
                return await self._respond(send, 200 if result["valid"] else 409, {
                    "integrity": result,
                })
            match = re.fullmatch(re.escape(_PREFIX) + r"/correlations/([0-9a-f-]{36})", path)
            if match:
                correlation_id = match.group(1)
                try:
                    if str(uuid.UUID(correlation_id)) != correlation_id:
                        raise ValueError("invalid")
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_correlation_id"})
                query = self._query(scope, {"after_sequence", "limit"})
                if query is None:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                after = self._integer(query, "after_sequence", 0, 0, 2**63 - 1)
                limit = self._integer(query, "limit", 200, 1, 200)
                events = await asyncio.to_thread(
                    self.audit_store.list_events, after_sequence=after, limit=limit,
                    correlation_id=correlation_id,
                )
                return await self._respond(send, 200, {
                    "correlation_id": correlation_id, "events": list(events),
                })
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError, RecursionError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})


    @staticmethod
    def _integer(query, name, default, minimum, maximum):
        values = query.get(name)
        if values is None:
            return default
        value = values[0]
        if not value.isascii() or not value.isdigit() or len(value) > 19:
            raise ValueError(name + "_invalid")
        result = int(value)
        if not minimum <= result <= maximum:
            raise ValueError(name + "_out_of_range")
        return result

    @staticmethod
    def _query(scope, allowed):
        raw = scope.get("query_string", b"")
        if not isinstance(raw, bytes) or len(raw) > 2048:
            return None
        try:
            values = parse_qs(
                raw.decode("ascii", "strict"), keep_blank_values=True,
                strict_parsing=True, max_num_fields=8,
            )
        except (ValueError, UnicodeDecodeError):
            return None
        if set(values) - allowed or any(len(items) != 1 for items in values.values()):
            return None
        return values

    @staticmethod
    def _has(user, permission):
        return permission in getattr(user, "permissions", frozenset())

    async def _user(self, scope):
        authorization = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        if len(authorization) > 1:
            return None
        raw = authorization[0].decode("latin-1") if authorization else ""
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
