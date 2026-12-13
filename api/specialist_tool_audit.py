"""Authenticated, read-only API for specialist tool audit evidence."""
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
        if not callable(getattr(auth_service, "resolve_session", None)):
            raise TypeError("auth_service_invalid")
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
                after = self._integer(query, "after_sequence", 0, 0, 2**63 - 1)
                limit = self._integer(query, "limit", 100, 1, 200)
                agent_id = self._single(query, "agent_id")
                correlation_id = self._single(query, "correlation_id")
                if agent_id is not None and not _AGENT_ID.fullmatch(agent_id):
                    return await self._respond(send, 400, {"error": "agent_id_invalid"})
                if correlation_id is not None:
                    correlation_id = self._uuid(correlation_id)
                events = await asyncio.to_thread(
                    self.audit_store.list_events, after_sequence=after, limit=limit,
                    agent_id=agent_id, correlation_id=correlation_id,
                )
                status = await asyncio.to_thread(self.audit_store.get_status)
                return await self._respond(send, 200, {
                    "events": list(events), "capacity": status,
                })

            if path == _PREFIX + "/status":
                status = await asyncio.to_thread(self.audit_store.get_status)
                return await self._respond(send, 200, {"capacity": status})

            if path == _PREFIX + "/integrity":
                result = await asyncio.to_thread(self.audit_store.verify_integrity)
                return await self._respond(send, 200 if result["valid"] else 409, {
                    "integrity": result,
                })

            match = re.fullmatch(re.escape(_PREFIX) + r"/correlations/([0-9a-fA-F-]{36})", path)
            if match:
                correlation_id = self._uuid(match.group(1))
                query = self._query(scope, {"after_sequence", "limit"})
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
        except (ValueError, TypeError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    def _has(user, permission):
        permissions = getattr(user, "permissions", frozenset())
        return isinstance(permissions, (set, frozenset)) and permission in permissions

    async def _user(self, scope):
        values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        if len(values) != 1:
            return None
        raw = values[0].decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    def _query(scope, allowed):
        raw = scope.get("query_string", b"")
        if not isinstance(raw, bytes) or len(raw) > 2_048:
            raise ValueError("query_too_large")
        parsed = parse_qs(
            raw.decode("ascii", "strict"), keep_blank_values=True,
            strict_parsing=True, max_num_fields=8,
        )
        if set(parsed) - allowed or any(len(values) != 1 for values in parsed.values()):
            raise ValueError("query_invalid")
        return parsed

    @staticmethod
    def _single(query, name):
        values = query.get(name)
        return None if values is None else values[0]

    @classmethod
    def _integer(cls, query, name, default, minimum, maximum):
        value = cls._single(query, name)
        if value is None:
            return default
        if not value.isascii() or not value.isdigit() or len(value) > 19:
            raise ValueError(name + "_invalid")
        parsed = int(value)
        if not minimum <= parsed <= maximum:
            raise ValueError(name + "_out_of_range")
        return parsed

    @staticmethod
    def _uuid(value):
        try:
            parsed = uuid.UUID(value)
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("correlation_id_invalid") from exc
        canonical = str(parsed)
        if canonical != value.lower():
            raise ValueError("correlation_id_invalid")
        return canonical

    @staticmethod
    async def _respond(send, status, payload):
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
