"""Authenticated, read-mostly operator API for specialist worker fleets.

Fleet startup remains a host-bootstrap responsibility. The API exposes
read-only health/audit inspection and one explicit, audited cooperative stop.
"""
from __future__ import annotations

import asyncio
import logging
from core.http_auth import bearer_token_from_scope
import json
from urllib.parse import parse_qs

from automation.specialist_worker_deployment import SpecialistWorkerFleet
from automation.worker_fleet_audit import WorkerFleetAuditStore
from automation.worker_fleet_observability import (
    stop_worker_fleet_with_report, worker_fleet_health_report,
)

_LOGGER = logging.getLogger(__name__)
_PREFIX = "/v1/worker-fleet"
_MAX_BODY = 1_000


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("non_finite_json")


class AuthenticatedWorkerFleetAPI:
    """Optional operator routes; no worker start/restart or arbitrary task API."""

    def __init__(self, app, auth_service, fleet, audit_store):
        if not isinstance(fleet, SpecialistWorkerFleet):
            raise TypeError("worker_fleet_invalid")
        if not isinstance(audit_store, WorkerFleetAuditStore):
            raise TypeError("worker_fleet_audit_store_invalid")
        if not callable(getattr(auth_service, "resolve_session", None)):
            raise TypeError("auth_service_invalid")
        self.app, self.auth = app, auth_service
        self.fleet, self.audit_store = fleet, audit_store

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
            method = scope.get("method", "GET").upper()
            if not self._has(user, "workers:read") and not self._has(user, "workers:manage"):
                return await self._respond(send, 403, {"error": "forbidden"})

            if path == _PREFIX and method == "GET":
                report = await asyncio.to_thread(worker_fleet_health_report, self.fleet)
                return await self._respond(send, 200, {"fleet": report.as_dict()})

            if path == _PREFIX + "/audit" and method == "GET":
                query = self._query(scope, {"after_sequence", "limit"})
                after = self._integer(query, "after_sequence", 0, 0, 2**63 - 1)
                limit = self._integer(query, "limit", 100, 1, 200)
                events = await asyncio.to_thread(
                    self.audit_store.list_events, after_sequence=after, limit=limit,
                )
                capacity = await asyncio.to_thread(self.audit_store.get_status)
                return await self._respond(send, 200, {
                    "events": list(events), "capacity": capacity,
                })

            if path == _PREFIX + "/audit/verify" and method == "GET":
                result = await asyncio.to_thread(self.audit_store.verify_integrity)
                return await self._respond(send, 200 if result["valid"] else 409, {
                    "integrity": result,
                })

            if path == _PREFIX + "/stop" and method == "POST":
                if not self._has(user, "workers:manage"):
                    return await self._respond(send, 403, {"error": "forbidden"})
                if not self._has_json_content_type(scope):
                    return await self._respond(send, 415, {"error": "application_json_required"})
                body = await self._body(receive)
                if set(body) != {"confirm"} or body["confirm"] is not True:
                    return await self._respond(send, 400, {
                        "error": "explicit_confirmation_required",
                    })
                report = await asyncio.to_thread(
                    stop_worker_fleet_with_report, self.fleet,
                    audit_store=self.audit_store,
                )
                status = 200 if report.outcome == "stopped" else 409
                return await self._respond(send, status, {"report": report.as_dict()})

            if path in {
                _PREFIX, _PREFIX + "/audit", _PREFIX + "/audit/verify", _PREFIX + "/stop",
            }:
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Log only bounded machine-style reason codes; never echo query/body data.
            reason = str(exc)
            if not (1 <= len(reason) <= 64 and all(
                character.islower() or character.isdigit() or character == "_"
                for character in reason
            )):
                reason = type(exc).__name__
            _LOGGER.info("worker_fleet_request_rejected reason=%s", reason)
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    def _has(user, permission):
        permissions = getattr(user, "permissions", frozenset())
        return isinstance(permissions, (set, frozenset)) and permission in permissions

    async def _user(self, scope):
        token = bearer_token_from_scope(scope)
        if token is None:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    def _query(scope, allowed):
        raw = scope.get("query_string", b"")
        if not isinstance(raw, bytes) or len(raw) > 2_048:
            raise ValueError("query_too_large")
        if not raw:
            return {}
        parsed = parse_qs(
            raw.decode("ascii", "strict"), keep_blank_values=True,
            strict_parsing=True, max_num_fields=4,
        )
        if set(parsed) - allowed or any(len(values) != 1 for values in parsed.values()):
            raise ValueError("query_invalid")
        return parsed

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
    def _has_json_content_type(scope):
        """Require exactly one UTF-8 JSON content type before reading stop bodies."""
        headers = scope.get("headers", ())
        if not isinstance(headers, (list, tuple)):
            return False
        values = [
            value for name, value in headers
            if isinstance(name, bytes) and name.lower() == b"content-type"
        ]
        if len(values) != 1 or not isinstance(values[0], bytes):
            return False
        try:
            raw = values[0].decode("ascii").strip()
        except UnicodeDecodeError:
            return False
        parts = [part.strip() for part in raw.split(";")]
        if not parts or parts[0].lower() != "application/json":
            return False
        if len(parts) == 1:
            return True
        if len(parts) != 2:
            return False
        key, separator, value = parts[1].partition("=")
        return bool(separator and key.strip().lower() == "charset"
                    and value.strip().strip('"').lower() == "utf-8")

    @staticmethod
    async def _body(receive):
        chunks, size = [], 0
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                raise ValueError("request_body_incomplete")
            chunk = message.get("body", b"")
            if not isinstance(chunk, bytes):
                raise ValueError("request_body_invalid")
            size += len(chunk)
            if size > _MAX_BODY:
                raise ValueError("request_body_too_large")
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        value = json.loads(
            b"".join(chunks).decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys, parse_constant=_reject_constant,
        )
        if type(value) is not dict:
            raise ValueError("request_body_invalid")
        return value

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
