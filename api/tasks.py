"""Authenticated, read-only owner-scoped task inspection API.

Task execution, approval, cancellation, retries and worker lifecycle operations
are deliberately not exposed by this surface.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict
import json
from typing import Any
from urllib.parse import parse_qs

from automation.task_runtime import TaskRuntime
from core.auth import BuiltInAuthService
from core.http_auth import bearer_token_from_scope

_MAX_LIMIT = 100
_MAX_QUERY_BYTES = 2048
_MAX_QUERY_FIELDS = 8
_MAX_PATH_CHARS = 512


class AuthenticatedTaskAPI:
    """ASGI wrapper exposing bounded task summaries, details and event history."""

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
        if method != "GET":
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        try:
            token = bearer_token_from_scope(scope)
            user = await asyncio.to_thread(self.auth.resolve_session, token) if token else None
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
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
        except (ValueError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "task_service_unavailable"})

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
