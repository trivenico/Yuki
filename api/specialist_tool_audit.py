"""Authenticated, read-only API for specialist tool audit evidence."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs
from automation.specialist_tool_audit import SpecialistToolAuditStore

_PREFIX = "/v1/specialist-tool-audit"
_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_CORRELATION = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class AuthenticatedSpecialistToolAuditAPI:
    """Expose bounded audit reads to authenticated operators; never mutate the ledger."""

    def __init__(self, app, auth_service, audit_store: SpecialistToolAuditStore):
        if not isinstance(audit_store, SpecialistToolAuditStore):
            raise TypeError("audit_store_invalid")
        self.app, self.auth, self.store = app, auth_service, audit_store

    def __getattr__(self, name):
        if self.app is None:
            raise AttributeError(name)
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            if self.app is not None:
                await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        if path != _PREFIX and not path.startswith(_PREFIX + "/"):
            if self.app is not None:
                await self.app(scope, receive, send)
            else:
                await self._respond(send, 404, {"error": "not_found"})
            return
        try:
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            if "agents:read" not in getattr(user, "permissions", frozenset()):
                return await self._respond(send, 403, {"error": "forbidden"})
            if scope.get("method", "GET").upper() != "GET":
                return await self._respond(send, 405, {"error": "method_not_allowed"})

            if path == _PREFIX:
                query_raw = scope.get("query_string", b"")
                if not isinstance(query_raw, bytes) or len(query_raw) > 2_000:
                    raise ValueError("query_invalid")
                query = parse_qs(query_raw.decode("ascii"), keep_blank_values=True, strict_parsing=True)
                if set(query) - {"agent_id", "after_sequence", "limit"}:
                    raise ValueError("query_invalid")
                if any(len(values) != 1 for values in query.values()):
                    raise ValueError("query_invalid")
                agent_id = query.get("agent_id", [None])[0]
                if agent_id is not None and not _AGENT_ID.fullmatch(agent_id):
                    raise ValueError("agent_id_invalid")
                after = self._integer(query.get("after_sequence", ["0"])[0], minimum=0, maximum=2**63-1)
                limit = self._integer(query.get("limit", ["100"])[0], minimum=1, maximum=200)
                events = await asyncio.to_thread(
                    self.store.list_events, after_sequence=after, limit=limit, agent_id=agent_id,
                )
                status = await asyncio.to_thread(self.store.get_status)
                return await self._respond(send, 200, {"events": list(events), "capacity": status})

            if path == _PREFIX + "/integrity":
                result = await asyncio.to_thread(self.store.verify_integrity)
                return await self._respond(send, 200, {"integrity": result})
            if path == _PREFIX + "/status":
                result = await asyncio.to_thread(self.store.get_status)
                return await self._respond(send, 200, {"capacity": result})
            match = re.fullmatch(re.escape(_PREFIX) + r"/correlations/([0-9a-f-]{36})", path)
            if match:
                correlation_id = match.group(1)
                if not _CORRELATION.fullmatch(correlation_id):
                    raise ValueError("correlation_id_invalid")
                events = await asyncio.to_thread(
                    self.store.list_events, after_sequence=0, limit=200,
                    correlation_id=correlation_id,
                )
                return await self._respond(send, 200, {"events": list(events)})
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    async def _user(self, scope):
        # Reject duplicate credentials rather than choosing one according to
        # header ordering. Proxies and application servers can disagree about
        # duplicate Authorization headers, creating an authentication ambiguity.
        authorization_values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes)
            and isinstance(value, bytes)
            and key.lower() == b"authorization"
        ]
        if len(authorization_values) != 1:
            return None
        raw = authorization_values[0].decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if (
            not separator
            or scheme.lower() != "bearer"
            or not token
            or len(token) > 256
            or token.strip() != token
        ):
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    def _integer(value, *, minimum, maximum):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,19}", value):
            raise ValueError("integer_invalid")
        parsed = int(value)
        if not minimum <= parsed <= maximum:
            raise ValueError("integer_out_of_range")
        return parsed

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
