"""Authenticated owner-scoped task creation and inspection API.

Task execution, cancellation, retries and worker lifecycle operations are
deliberately not exposed by this surface. Approval is explicit, version-checked
and bound to the authenticated session and exact persisted definition.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict
import json
import logging
from typing import Any
from urllib.parse import parse_qs

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowConflict, WorkflowTransitionError
from core.auth import BuiltInAuthService
from core.http_auth import bearer_token_from_scope

_MAX_LIMIT = 100
_MAX_QUERY_BYTES = 2048
_MAX_QUERY_FIELDS = 8
_MAX_PATH_CHARS = 512
_MAX_BODY_BYTES = 64 * 1024
_MAX_BODY_CHUNKS = 32


class AuthenticatedTaskAPI:
    """ASGI wrapper for bounded task creation, explicit approval and inspection."""

    def __init__(self, app: Any, auth_service: BuiltInAuthService, task_runtime: TaskRuntime):
        if not callable(app):
            raise TypeError("app must be callable")
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(task_runtime, TaskRuntime):
            raise TypeError("task_runtime must be a TaskRuntime")
        self.app = app
        self.auth = auth_service
        self.tasks = task_runtime

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            raise RuntimeError("AuthenticatedTaskAPI supports HTTP scopes only")
        path = scope.get("path", "/")
        if path != "/v1/tasks" and not path.startswith("/v1/tasks/"):
            await self.app(scope, receive, send)
            return
        if not isinstance(path, str) or len(path) > _MAX_PATH_CHARS:
            return await self._respond(send, 404, {"error": "task_not_found"})
        method = scope.get("method", "GET").upper()
        if method not in {"GET", "POST"}:
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        if method == "POST" and path != "/v1/tasks" and not (
            path.startswith("/v1/tasks/") and path.endswith("/approve")
        ):
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        try:
            token = bearer_token_from_scope(scope)
            user = await asyncio.to_thread(self.auth.resolve_session, token) if token else None
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            if method == "POST" and path != "/v1/tasks":
                task_id = path[len("/v1/tasks/"):-len("/approve")].rstrip("/")
                if not self._valid_task_id(task_id):
                    return await self._respond(send, 404, {"error": "task_not_found"})
                if "task:approve" not in user.permissions:
                    return await self._respond(send, 403, {"error": "task_access_denied"})
                if scope.get("query_string", b"") not in (b"", None):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                payload = await self._read_json_body(receive, scope.get("headers", []))
                if (
                    not isinstance(payload, dict)
                    or set(payload) != {"expected_version"}
                    or type(payload["expected_version"]) is not int
                    or payload["expected_version"] < 0
                ):
                    return await self._respond(send, 400, {"error": "invalid_approval_request"})
                record = await asyncio.to_thread(
                    self.tasks.approve,
                    actor_id=user.user_id,
                    task_id=task_id,
                    session_id=token,
                    expected_version=payload["expected_version"],
                )
                return await self._respond(send, 200, {
                    "task": asdict(record),
                    "approval": {"approved": True, "approved_by": user.user_id},
                })
            if method == "POST":
                if "task:create" not in user.permissions:
                    return await self._respond(send, 403, {"error": "task_access_denied"})
                if scope.get("query_string", b"") not in (b"", None):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                idempotency_key = self._idempotency_key(scope.get("headers", []))
                payload = await self._read_json_body(receive, scope.get("headers", []))
                if not isinstance(payload, dict) or set(payload) != {"name", "steps"}:
                    return await self._respond(send, 400, {"error": "invalid_task_definition"})
                if not isinstance(payload["name"], str) or not isinstance(payload["steps"], list):
                    return await self._respond(send, 400, {"error": "invalid_task_definition"})
                # User-submitted work is always approval-gated, even if the
                # request attempts to opt out. Approval remains a separate,
                # authenticated operation bound to the persisted definition.
                steps = [
                    ({**step, "requires_approval": True} if isinstance(step, dict) else step)
                    for step in payload["steps"]
                ]
                record = await asyncio.to_thread(
                    self.tasks.enqueue,
                    actor_id=user.user_id,
                    idempotency_key=idempotency_key,
                    name=payload["name"],
                    steps=steps,
                )
                return await self._respond(send, 201, asdict(record))
            query_raw = scope.get("query_string", b"")
            if not isinstance(query_raw, bytes) or len(query_raw) > _MAX_QUERY_BYTES:
                return await self._respond(send, 400, {"error": "invalid_query"})
            query_text = query_raw.decode("utf-8", errors="strict")
            query = parse_qs(
                query_text, keep_blank_values=True, strict_parsing=True,
                encoding="utf-8", errors="strict", max_num_fields=_MAX_QUERY_FIELDS,
            )
            if any(len(values) != 1 for values in query.values()):
                return await self._respond(send, 400, {"error": "invalid_query"})
            if path == "/v1/tasks":
                if "task:list" not in user.permissions:
                    return await self._respond(send, 403, {"error": "task_access_denied"})
                if set(query) - {"limit", "state"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                limit = self._limit(query.get("limit", ["50"])[0])
                state = query.get("state", [None])[0]
                records = await asyncio.to_thread(
                    self.tasks.list_task_summaries,
                    actor_id=user.user_id, state=state, limit=limit,
                )
                return await self._respond(send, 200, {"tasks": [asdict(item) for item in records]})
            suffix = path[len("/v1/tasks/"):]
            if not suffix or "/" in suffix and not suffix.endswith("/events"):
                return await self._respond(send, 404, {"error": "task_not_found"})
            if suffix.endswith("/events"):
                task_id = suffix[:-len("/events")].rstrip("/")
                if "task:read" not in user.permissions:
                    return await self._respond(send, 403, {"error": "task_access_denied"})
                if not self._valid_task_id(task_id):
                    return await self._respond(send, 404, {"error": "task_not_found"})
                if query.keys() - {"limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                limit = self._limit(query.get("limit", ["100"])[0])
                events = await asyncio.to_thread(
                    self.tasks.recent_events, actor_id=user.user_id,
                    task_id=task_id, limit=limit,
                )
                return await self._respond(send, 200, {"events": [asdict(item) for item in events]})
            if query:
                return await self._respond(send, 400, {"error": "invalid_query"})
            if "task:read" not in user.permissions:
                return await self._respond(send, 403, {"error": "task_access_denied"})
            if not self._valid_task_id(suffix):
                return await self._respond(send, 404, {"error": "task_not_found"})
            record = await asyncio.to_thread(
                self.tasks.get, actor_id=user.user_id, task_id=suffix,
            )
            return await self._respond(send, 200, asdict(record))
        except PermissionError:
            return await self._respond(send, 403, {"error": "task_access_denied"})
        except KeyError:
            return await self._respond(send, 404, {"error": "task_not_found"})
        except WorkflowConflict:
            return await self._respond(send, 409, {"error": "task_version_conflict"})
        except WorkflowTransitionError:
            return await self._respond(send, 409, {"error": "task_transition_conflict"})
        except (ValueError, UnicodeDecodeError):
            # An unfiltered owner task listing has no client-controlled filter
            # values. Preserve the generic response while recording an internal
            # traceback if this supposedly valid path raises a validation error.
            if method == "GET" and path == "/v1/tasks" and not scope.get("query_string", b""):
                logging.getLogger(__name__).exception("unfiltered task listing failed validation")
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "task_service_unavailable"})

    @staticmethod
    def _idempotency_key(headers) -> str:
        if not isinstance(headers, (list, tuple)):
            raise ValueError("invalid_headers")
        values = []
        for item in headers:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("invalid_headers")
            name, value = item
            if isinstance(name, bytes) and name.lower() == b"idempotency-key":
                if not isinstance(value, bytes):
                    raise ValueError("invalid_idempotency_key")
                try:
                    values.append(value.decode("ascii"))
                except UnicodeDecodeError:
                    raise ValueError("invalid_idempotency_key") from None
        if len(values) != 1:
            raise ValueError("idempotency_key_required")
        value = values[0]
        if (
            not 1 <= len(value) <= 200
            or value != value.strip()
            or any(ord(char) < 33 or ord(char) > 126 for char in value)
        ):
            raise ValueError("invalid_idempotency_key")
        return value

    @staticmethod
    async def _read_json_body(receive, headers) -> dict:
        content_types = [
            value for name, value in headers
            if isinstance(name, bytes) and name.lower() == b"content-type"
        ]
        if len(content_types) != 1 or not isinstance(content_types[0], bytes):
            raise ValueError("content_type_required")
        media_type = content_types[0].split(b";", 1)[0].strip().lower()
        if media_type != b"application/json":
            raise ValueError("application_json_required")
        chunks = []
        total = 0
        for _ in range(_MAX_BODY_CHUNKS):
            message = await receive()
            if message.get("type") == "http.disconnect":
                raise ValueError("request_disconnected")
            if message.get("type") != "http.request":
                raise ValueError("invalid_request_body")
            chunk = message.get("body", b"")
            if not isinstance(chunk, bytes):
                raise ValueError("invalid_request_body")
            total += len(chunk)
            if total > _MAX_BODY_BYTES:
                raise ValueError("request_body_too_large")
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        else:
            raise ValueError("too_many_body_chunks")
        raw = b"".join(chunks)
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate_json_key")
                result[key] = value
            return result
        def reject_constant(_value):
            raise ValueError("non_finite_json_number")
        try:
            return json.loads(
                raw.decode("utf-8", errors="strict"),
                object_pairs_hook=unique_object,
                parse_constant=reject_constant,
            )
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError("invalid_json") from None

    @staticmethod
    def _valid_task_id(task_id: str) -> bool:
        return (
            isinstance(task_id, str) and 1 <= len(task_id) <= 200
            and "/" not in task_id
            and all(ord(char) >= 32 and ord(char) != 127 for char in task_id)
        )

    @staticmethod
    def _limit(raw: str) -> int:
        if not isinstance(raw, str) or not raw.isascii() or not raw.isdecimal():
            raise ValueError("limit must be a decimal integer")
        value = int(raw)
        if not 1 <= value <= _MAX_LIMIT:
            raise ValueError("limit out of range")
        return value

    @staticmethod
    async def _respond(send, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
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


__all__ = ["AuthenticatedTaskAPI"]
