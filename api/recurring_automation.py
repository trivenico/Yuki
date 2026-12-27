"""Authenticated owner-scoped API for durable recurring workflow schedules.

This API manages schedule definitions only. It never starts a scheduler, executes
workflow steps, or bypasses the existing task approval/execution boundary.
"""
from __future__ import annotations

import asyncio
from datetime import date, time
import json
import re
from urllib.parse import parse_qs

from api.request_body import RequestBodyTooLarge
from automation.recurrence import RecurrenceRule
from automation.recurring_automation_store import (
    RecurringAutomationConflict,
    RecurringAutomationStore,
)
from core.auth import BuiltInAuthService
from core.http_auth import bearer_token_from_scope

_PREFIX = "/v1/recurring/schedules"
_MAX_BODY = 16 * 1024
_SCHEDULE_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("non_finite_json_constant")


def _schedule_payload(schedule):
    rule = schedule.rule
    return {
        "schedule_id": schedule.schedule_id,
        "name": schedule.name,
        "frequency": rule.frequency,
        "start_date": rule.start_date.isoformat(),
        "local_time": rule.local_time.isoformat(),
        "timezone_name": rule.timezone_name,
        "interval": rule.interval,
        "weekdays": list(rule.weekdays),
        "day_of_month": rule.day_of_month,
        "enabled": schedule.enabled,
        "next_due_at": schedule.next_due_at.isoformat(),
        "version": schedule.version,
        "workflow_definition": schedule.workflow_definition,
    }


class AuthenticatedRecurringAutomationAPI:
    """Expose owner-scoped recurring schedule controls behind bearer auth."""

    def __init__(self, app, auth_service: BuiltInAuthService, store: RecurringAutomationStore):
        if not callable(app):
            raise TypeError("app_must_be_callable")
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service_must_be_BuiltInAuthService")
        if not isinstance(store, RecurringAutomationStore):
            raise TypeError("store_must_be_RecurringAutomationStore")
        self.app = app
        self.auth = auth_service
        self.store = store

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if path != _PREFIX and not path.startswith(_PREFIX + "/"):
            return await self.app(scope, receive, send)

        token = bearer_token_from_scope(scope)
        if token is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        try:
            user = await asyncio.to_thread(self.auth.resolve_session, token)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            method = scope.get("method", "GET").upper()

            if path == _PREFIX:
                if method == "GET":
                    query = self._query(scope)
                    if set(query) - {"limit"} or any(len(v) != 1 for v in query.values()):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    raw_limit = query.get("limit", ["50"])[0]
                    if not re.fullmatch(r"[0-9]{1,3}", raw_limit):
                        return await self._respond(send, 400, {"error": "invalid_limit"})
                    schedules = await asyncio.to_thread(
                        self.store.list_schedules, owner_id=user.user_id, limit=int(raw_limit),
                    )
                    return await self._respond(send, 200, {
                        "schedules": [_schedule_payload(item) for item in schedules],
                    })
                if method == "POST":
                    payload = await self._body(receive)
                    required = {
                        "name", "frequency", "start_date", "local_time", "timezone_name",
                        "interval", "weekdays", "day_of_month", "workflow_definition",
                    }
                    if set(payload) != required:
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    if (not isinstance(payload["start_date"], str)
                            or not isinstance(payload["local_time"], str)
                            or not isinstance(payload["timezone_name"], str)
                            or not isinstance(payload["frequency"], str)
                            or not isinstance(payload["weekdays"], list)):
                        return await self._respond(send, 400, {"error": "invalid_recurrence_rule"})
                    rule = RecurrenceRule(
                        frequency=payload["frequency"],
                        start_date=date.fromisoformat(payload["start_date"]),
                        local_time=time.fromisoformat(payload["local_time"]),
                        timezone_name=payload["timezone_name"],
                        interval=payload["interval"],
                        weekdays=tuple(payload["weekdays"]),
                        day_of_month=payload["day_of_month"],
                    )
                    definition = payload["workflow_definition"]
                    if not isinstance(definition, list) or not definition:
                        return await self._respond(send, 400, {"error": "workflow_definition_required"})
                    # Every recurring occurrence must return to the owner's approval
                    # boundary; a schedule must not silently grant future execution.
                    if any(
                        not isinstance(step, dict)
                        or step.get("requires_approval", True) is not True
                        for step in definition
                    ):
                        return await self._respond(
                            send, 400, {"error": "recurring_workflows_require_approval"},
                        )
                    schedule = await asyncio.to_thread(
                        self.store.create, owner_id=user.user_id, name=payload["name"],
                        rule=rule, workflow_definition=definition,
                    )
                    return await self._respond(send, 201, {
                        "schedule": _schedule_payload(schedule),
                    })
                return await self._respond(send, 405, {"error": "method_not_allowed"})

            match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{16,128})(/enabled)?", path)
            if match is None:
                return await self._respond(send, 404, {"error": "not_found"})
            schedule_id, enabled_suffix = match.groups()
            if not _SCHEDULE_ID.fullmatch(schedule_id):
                return await self._respond(send, 404, {"error": "schedule_not_found"})

            if enabled_suffix:
                if method != "PUT":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                payload = await self._body(receive)
                if (set(payload) != {"enabled", "expected_version"}
                        or type(payload["enabled"]) is not bool
                        or type(payload["expected_version"]) is not int
                        or payload["expected_version"] < 0):
                    return await self._respond(send, 400, {"error": "invalid_schedule_update"})
                schedule = await asyncio.to_thread(
                    self.store.set_enabled, owner_id=user.user_id,
                    schedule_id=schedule_id, enabled=payload["enabled"],
                    expected_version=payload["expected_version"],
                )
                return await self._respond(send, 200, {"schedule": _schedule_payload(schedule)})

            if method != "GET":
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            schedule = await asyncio.to_thread(
                self.store.get, owner_id=user.user_id, schedule_id=schedule_id,
            )
            if schedule is None:
                return await self._respond(send, 404, {"error": "schedule_not_found"})
            return await self._respond(send, 200, {"schedule": _schedule_payload(schedule)})
        except RequestBodyTooLarge:
            return await self._respond(send, 413, {"error": "request_too_large"})
        except RecurringAutomationConflict:
            return await self._respond(send, 409, {"error": "schedule_version_conflict"})
        except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "recurring_automation_unavailable"})

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        count = 0
        while True:
            event = await receive()
            if not isinstance(event, dict):
                raise ValueError("invalid_request_event")
            if event.get("type") == "http.disconnect":
                raise ValueError("client_disconnected")
            if event.get("type") != "http.request":
                continue
            chunk = event.get("body", b"")
            if not isinstance(chunk, bytes):
                raise ValueError("invalid_request_chunk")
            count += 1
            if count > 32 or len(chunks) + len(chunk) > _MAX_BODY:
                raise RequestBodyTooLarge("request_body_too_large")
            chunks.extend(chunk)
            if not event.get("more_body", False):
                break
        value = json.loads(
            chunks.decode("utf-8") or "{}",
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if not isinstance(value, dict):
            raise ValueError("request_body_must_be_object")
        return value

    @staticmethod
    def _query(scope):
        raw = scope.get("query_string", b"")
        if not isinstance(raw, bytes) or len(raw) > 1024:
            raise ValueError("query_too_large")
        return parse_qs(
            raw.decode("ascii", "strict"), max_num_fields=2,
            keep_blank_values=True, strict_parsing=True,
        )

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
            (b"content-length", str(len(body)).encode("ascii")),
        ]})
        await send({"type": "http.response.body", "body": body})


__all__ = ["AuthenticatedRecurringAutomationAPI"]
