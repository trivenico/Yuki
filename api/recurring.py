"""Authenticated owner-scoped ASGI API for recurring automation schedules."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import date, time
import json
import re
from urllib.parse import parse_qs

from automation.recurrence import RecurrenceRule
from automation.recurring_job_store import RecurringJobConflict, RecurringJobStore

_PREFIX = "/v1/automation/recurring"
_MAX_BODY = 12_000
_JOB_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_CREATE_FIELDS = {"name", "rule", "workflow_definition"}
_RULE_FIELDS = {"frequency", "start_date", "local_time", "timezone_name", "interval", "weekdays", "day_of_month"}


class AuthenticatedRecurringAutomationAPI:
    """Schedule CRUD whose owner identity comes only from a valid bearer session."""

    def __init__(self, app, auth_service, store: RecurringJobStore):
        if not isinstance(store, RecurringJobStore):
            raise TypeError("store must be a RecurringJobStore")
        self.app = app
        self.auth = auth_service
        self.store = store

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
        try:
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            method = scope.get("method", "GET").upper()
            if path == _PREFIX:
                if method == "POST":
                    payload = await self._body(receive)
                    if set(payload) != _CREATE_FIELDS or not isinstance(payload.get("rule"), dict):
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    rule_data = payload["rule"]
                    if set(rule_data) - _RULE_FIELDS or not {"frequency", "start_date", "local_time", "timezone_name"} <= set(rule_data):
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    rule = RecurrenceRule(
                        frequency=rule_data["frequency"],
                        start_date=date.fromisoformat(rule_data["start_date"]),
                        local_time=time.fromisoformat(rule_data["local_time"]),
                        timezone_name=rule_data["timezone_name"],
                        interval=rule_data.get("interval", 1),
                        weekdays=tuple(rule_data.get("weekdays", ())),
                        day_of_month=rule_data.get("day_of_month"),
                    )
                    job = await asyncio.to_thread(
                        self.store.create, name=payload["name"], rule=rule,
                        workflow_definition=payload["workflow_definition"],
                        owner_id=user.user_id,
                    )
                    return await self._respond(send, 201, {"job": self._job(job)})
                if method == "GET":
                    query = self._query(scope)
                    if set(query) - {"enabled", "limit"}:
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    enabled = None
                    if "enabled" in query:
                        if query["enabled"] not in {"true", "false"}:
                            return await self._respond(send, 400, {"error": "invalid_query"})
                        enabled = query["enabled"] == "true"
                    limit = self._limit(query.get("limit", "50"))
                    jobs = await asyncio.to_thread(
                        self.store.list_jobs, owner_id=user.user_id, enabled=enabled, limit=limit,
                    )
                    return await self._respond(send, 200, {"jobs": [self._job(job) for job in jobs]})
                return await self._respond(send, 405, {"error": "method_not_allowed"})

            match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{16,64})(?:/(pause|resume|cancel|occurrences|audit))?", path)
            if match is None:
                return await self._respond(send, 404, {"error": "not_found"})
            job_id, action = match.groups()
            if not _JOB_ID.fullmatch(job_id):
                return await self._respond(send, 404, {"error": "not_found"})
            if action == "audit" and method == "GET":
                if await asyncio.to_thread(self.store.get, job_id, owner_id=user.user_id) is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                query = self._query(scope)
                if set(query) - {"limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                events = await asyncio.to_thread(
                    self.store.list_audit_events, job_id, owner_id=user.user_id,
                    limit=self._limit(query.get("limit", "50")),
                )
                return await self._respond(send, 200, {"events": events})
            if action == "occurrences" and method == "GET":
                if await asyncio.to_thread(self.store.get, job_id, owner_id=user.user_id) is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                query = self._query(scope)
                if set(query) - {"limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                occurrences = await asyncio.to_thread(
                    self.store.list_occurrences, job_id, owner_id=user.user_id,
                    limit=self._limit(query.get("limit", "50")),
                )
                return await self._respond(send, 200, {"occurrences": [asdict(item) for item in occurrences]})
            if action in {"pause", "resume", "cancel"} and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"expected_version"} or type(payload["expected_version"]) is not int or payload["expected_version"] < 0:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                operation = getattr(self.store, action)
                job = await asyncio.to_thread(
                    operation, job_id, expected_version=payload["expected_version"],
                    owner_id=user.user_id,
                )
                return await self._respond(send, 200, {"job": self._job(job)})
            if action is None and method == "GET":
                job = await asyncio.to_thread(self.store.get, job_id, owner_id=user.user_id)
                return await self._respond(
                    send, 200 if job else 404,
                    {"job": self._job(job)} if job else {"error": "not_found"},
                )
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except RecurringJobConflict:
            return await self._respond(send, 409, {"error": "version_conflict"})
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    async def _user(self, scope):
        authorization_values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        # ASGI permits repeated header fields. Never let dictionary overwrite
        # order choose which bearer identity is authenticated.
        if len(authorization_values) != 1:
            return None
        raw = authorization_values[0].decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    def _job(job):
        value = asdict(job)
        value["rule"]["start_date"] = job.rule.start_date.isoformat()
        value["rule"]["local_time"] = job.rule.local_time.isoformat()
        value["rule"]["weekdays"] = list(job.rule.weekdays)
        return value

    @staticmethod
    def _limit(raw):
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,3}", raw):
            raise ValueError("invalid limit")
        value = int(raw)
        if not 1 <= value <= 100:
            raise ValueError("limit out of range")
        return value

    @staticmethod
    def _query(scope):
        raw = scope.get("query_string", b"")
        if not isinstance(raw, bytes) or len(raw) > 2048:
            raise ValueError("query too large")
        values = parse_qs(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True)
        if any(len(items) != 1 for items in values.values()):
            raise ValueError("duplicate query parameter")
        return {key: items[0] for key, items in values.items()}

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                raise ValueError("client_disconnected")
            if event.get("type") != "http.request":
                continue
            chunks.extend(event.get("body", b""))
            if len(chunks) > _MAX_BODY:
                raise ValueError("request_too_large")
            if not event.get("more_body", False):
                break
        value = json.loads(chunks.decode("utf-8") or "{}")
        if not isinstance(value, dict):
            raise ValueError("request_must_be_object")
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
