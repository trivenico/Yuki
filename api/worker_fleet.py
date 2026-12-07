"""Authenticated, read-mostly operator API for specialist worker fleets.

Fleet startup remains a host-bootstrap responsibility. This API exposes
read-only health/audit inspection and one explicit, permission-gated
cooperative fleet-stop action.
"""
from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qs

from automation.specialist_worker_deployment import SpecialistWorkerFleet
from automation.worker_fleet_audit import WorkerFleetAuditStore
from automation.worker_fleet_observability import (
    stop_worker_fleet_with_report,
    worker_fleet_health_report,
)

_PREFIX = "/v1/worker-fleet"
_MAX_BODY = 1_000


class AuthenticatedWorkerFleetAPI:
    def __init__(self, app, auth_service, fleet: SpecialistWorkerFleet,
                 audit_store: WorkerFleetAuditStore):
        if not isinstance(fleet, SpecialistWorkerFleet):
            raise TypeError("worker_fleet_invalid")
        if not isinstance(audit_store, WorkerFleetAuditStore):
            raise TypeError("worker_fleet_audit_store_invalid")
        self.app = app
        self.auth = auth_service
        self.fleet = fleet
        self.audit_store = audit_store

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not (
            scope.get("path") == _PREFIX or scope.get("path", "").startswith(_PREFIX + "/")
        ):
            await self.app(scope, receive, send)
            return
        try:
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            path = scope.get("path", "")
            method = scope.get("method", "GET").upper()
            if not self._has(user, "workers:read") and not self._has(user, "workers:manage"):
                return await self._respond(send, 403, {"error": "forbidden"})
            if path == _PREFIX and method == "GET":
                report = await asyncio.to_thread(worker_fleet_health_report, self.fleet)
                return await self._respond(send, 200, {"fleet": report.as_dict()})
            if path == _PREFIX + "/audit" and method == "GET":
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"after_sequence", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                try:
                    after = int(query.get("after_sequence", ["0"])[0])
                    limit = int(query.get("limit", ["100"])[0])
                    events = await asyncio.to_thread(
                        self.audit_store.list_events, after_sequence=after, limit=limit,
                    )
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                return await self._respond(send, 200, {"events": list(events)})
            if path == _PREFIX + "/audit/verify" and method == "GET":
                result = await asyncio.to_thread(self.audit_store.verify_integrity)
                return await self._respond(send, 200 if result["valid"] else 409, {
                    "integrity": result,
                })
            if path == _PREFIX + "/stop" and method == "POST":
                if not self._has(user, "workers:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                body = await self._body(receive)
                if set(body) != {"confirm"} or body["confirm"] is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                report = await asyncio.to_thread(
                    stop_worker_fleet_with_report, self.fleet, audit_store=self.audit_store,
                )
                status = 200 if report.outcome == "stopped" else 409
                return await self._respond(send, status, {"report": report.as_dict()})
            if path in {_PREFIX, _PREFIX + "/audit", _PREFIX + "/audit/verify", _PREFIX + "/stop"}:
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    def _has(user, permission):
        return permission in getattr(user, "permissions", frozenset())

    async def _user(self, scope):
        headers = {key.lower(): value for key, value in scope.get("headers", [])
                   if isinstance(key, bytes) and isinstance(value, bytes)}
        raw = headers.get(b"authorization", b"").decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    async def _body(receive):
        chunks, size = [], 0
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                continue
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > _MAX_BODY:
                raise ValueError("request_body_too_large")
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        value = json.loads(b"".join(chunks).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("request_body_invalid")
        return value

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
