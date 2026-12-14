"""Authenticated owner-scoped API for the durable event inbox.

The API accepts only allow-listed event types and maps each to a fixed,
approval-gated workflow definition. Clients cannot submit workflow actions.
"""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs

from automation.event_inbox import ALLOWED_EVENT_TYPES, EventConflict, EventInboxStore

_PREFIX = "/v1/events"
_MAX_BODY_BYTES = 20 * 1024
_DEFINITIONS = {
    "task.created": (
        "event-task-review",
        [{"name": "review-event", "action": "emit",
          "argument": "Review the incoming task event.", "requires_approval": True}],
    ),
    "task.completed": (
        "event-completion-review",
        [{"name": "review-completion", "action": "emit",
          "argument": "Review the completed task event.", "requires_approval": True}],
    ),
    "calendar.event.created": (
        "event-calendar-review",
        [{"name": "review-calendar-event", "action": "emit",
          "argument": "Review the incoming calendar event.", "requires_approval": True}],
    ),
    "email.received": (
        "event-email-review",
        [{"name": "review-email-event", "action": "emit",
          "argument": "Review the incoming email event.", "requires_approval": True}],
    ),
}
if frozenset(_DEFINITIONS) != ALLOWED_EVENT_TYPES:
    raise RuntimeError("event_type_definition_catalog_mismatch")

_EVENT_REFERENCE_FIELDS = {
    "task.created": "task_ref",
    "task.completed": "task_ref",
    "calendar.event.created": "event_ref",
    "email.received": "message_ref",
}


def _validate_event_payload(event_type: str, payload: dict) -> dict[str, str]:
    """Accept only one opaque external reference; never persist message bodies or free text."""
    field = _EVENT_REFERENCE_FIELDS[event_type]
    if set(payload) != {field}:
        raise ValueError("event_payload_must_contain_only_the_external_reference")
    value = payload[field]
    if (
        not isinstance(value, str) or not value.strip()
        or len(value) > 256 or "\\x00" in value
    ):
        raise ValueError("event_reference_invalid")
    return {field: value.strip()}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("non_finite_json_constant")


class AuthenticatedEventInboxAPI:
    def __init__(self, app, auth_service, event_inbox_store: EventInboxStore):
        if not isinstance(event_inbox_store, EventInboxStore):
            raise TypeError("event_inbox_store must be an EventInboxStore")
        if not callable(getattr(auth_service, "resolve_session", None)):
            raise TypeError("auth_service must provide resolve_session()")
        self.app = app
        self.auth = auth_service
        self.store = event_inbox_store

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if path != _PREFIX and not path.startswith(_PREFIX + "/"):
            return await self.app(scope, receive, send)
        if not callable(self.app):
            return await self._respond(send, 503, {"error": "event_api_unavailable"})

        user = await self._user(scope)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        method = scope.get("method", "GET").upper()
        try:
            if path == _PREFIX:
                if method == "POST":
                    body = await self._body(receive)
                    if set(body) != {"event_type", "idempotency_key", "payload"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    event_type = body["event_type"]
                    if not isinstance(event_type, str) or event_type not in ALLOWED_EVENT_TYPES:
                        return await self._respond(send, 400, {"error": "event_type_not_allowed"})
                    if not isinstance(body["idempotency_key"], str):
                        return await self._respond(send, 400, {"error": "idempotency_key_invalid"})
                    if not isinstance(body["payload"], dict):
                        return await self._respond(send, 400, {"error": "payload_invalid"})
                    payload = _validate_event_payload(event_type, body["payload"])
                    workflow_name, definition = _DEFINITIONS[event_type]
                    event = self.store.accept(
                        owner_id=user.user_id, event_type=event_type,
                        idempotency_key=body["idempotency_key"],
                        payload=payload, workflow_name=workflow_name,
                        definition=definition,
                    )
                    return await self._respond(send, 202, {"event": event})
                if method == "GET":
                    raw = scope.get("query_string", b"")
                    if not isinstance(raw, bytes) or len(raw) > 2048:
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    query = parse_qs(
                        raw.decode("ascii", "strict"), max_num_fields=2,
                        keep_blank_values=True, strict_parsing=True,
                    )
                    if set(query) - {"limit"} or any(len(values) != 1 for values in query.values()):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    limit = int(query.get("limit", ["50"])[0])
                    events = self.store.list(owner_id=user.user_id, limit=limit)
                    return await self._respond(send, 200, {"events": list(events)})
                return await self._respond(send, 405, {"error": "method_not_allowed"})

            match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{1,128})", path)
            if match is None:
                return await self._respond(send, 404, {"error": "not_found"})
            if method != "GET":
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            event = self.store.get(match.group(1), owner_id=user.user_id)
            if event is None:
                return await self._respond(send, 404, {"error": "event_not_found"})
            return await self._respond(send, 200, {"event": event})
        except EventConflict:
            return await self._respond(send, 409, {"error": "event_conflict"})
        except (UnicodeError, ValueError, TypeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_event_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "event_service_error"})

    async def _user(self, scope):
        authorization = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        if len(authorization) != 1:
            return None
        raw = authorization[0].decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        token = token.strip()
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    async def _body(self, receive):
        chunks = []
        size = 0
        chunk_count = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                raise ValueError("client_disconnected")
            if message.get("type") != "http.request":
                continue
            chunk = message.get("body", b"")
            if not isinstance(chunk, bytes):
                raise ValueError("request_chunk_invalid")
            chunk_count += 1
            if chunk_count > 64:
                raise ValueError("request_chunk_count_exceeded")
            size += len(chunk)
            if size > _MAX_BODY_BYTES:
                raise ValueError("request_body_too_large")
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        try:
            value = json.loads(
                b"".join(chunks).decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid_json") from exc
        if not isinstance(value, dict):
            raise ValueError("request_body_must_be_object")
        return value

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"cache-control", b"no-store"),
            (b"content-length", str(len(body)).encode("ascii")),
        ]})
        await send({"type": "http.response.body", "body": body})
