"""Authenticated owner-scoped coding task management API.

Users can create and edit their own draft plans, attach patches, submit them
for human review, or cancel/delete their own drafts. Approval is intentionally
not exposed by this user-facing API.
"""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs

from api.auth_headers import single_authorization_header

from core.coding_tasks import (
    CodingTaskConflict, CodingTaskStore, CodingTaskTransitionError,
)

_PREFIX = "/v1/my/coding-tasks"
_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_MAX_BODY = 300 * 1024


class AuthenticatedCodingTaskAPI:
    """ASGI API whose ownership boundary is derived only from the session."""

    def __init__(self, app, auth_service, store: CodingTaskStore):
        if not isinstance(store, CodingTaskStore):
            raise TypeError("store must be a CodingTaskStore")
        self.app, self.auth, self.store = app, auth_service, store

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
            owner_id = user.user_id
            method = scope.get("method", "GET").upper()
            if path == _PREFIX:
                if method == "GET":
                    query = self._query(scope)
                    if set(query) - {"state", "limit"}:
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    state = query.get("state")
                    if state is not None and state not in {
                        "draft", "ready_for_review", "approved", "completed", "rejected", "cancelled"
                    }:
                        return await self._respond(send, 400, {"error": "invalid_state"})
                    raw_limit = query.get("limit", "50")
                    if not re.fullmatch(r"[0-9]{1,3}", raw_limit):
                        return await self._respond(send, 400, {"error": "invalid_limit"})
                    limit = int(raw_limit)
                    if not 1 <= limit <= 200:
                        return await self._respond(send, 400, {"error": "invalid_limit"})
                    states = (state,) if state else ()
                    tasks = await asyncio.to_thread(
                        self.store.list_for_owner, owner_id=owner_id, states=states, limit=limit
                    )
                    return await self._respond(send, 200, {"tasks": [self._task(t) for t in tasks]})
                if method == "POST":
                    headers = self._headers(scope)
                    key = headers.get(b"idempotency-key", b"").decode("latin-1")
                    if not key or len(key) > 200:
                        return await self._respond(send, 400, {"error": "idempotency_key_required"})
                    body = await self._body(receive)
                    if set(body) != {"goal", "workspace"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    task = await asyncio.to_thread(
                        self.store.create, idempotency_key=key, goal=body["goal"],
                        workspace=body["workspace"], owner_id=owner_id,
                    )
                    return await self._respond(send, 201, {"task": self._task(task)})
                return await self._respond(send, 405, {"error": "method_not_allowed"})

            match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{16,64})(?:/(plan|patch|submit|cancel))?", path)
            if match is None:
                return await self._respond(send, 404, {"error": "not_found"})
            task_id, action = match.group(1), match.group(2)
            if method == "GET" and action is None:
                task = await asyncio.to_thread(self.store.get_for_owner, task_id, owner_id=owner_id)
                return await self._respond(send, 200, {"task": self._task(task)})
            if method == "PUT" and action in {"plan", "patch"}:
                body = await self._body(receive)
                if isinstance(body.get("expected_version"), bool) or not isinstance(body.get("expected_version"), int):
                    return await self._respond(send, 400, {"error": "expected_version_required"})
                if action == "plan":
                    if set(body) != {"expected_version", "plan"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    task = await asyncio.to_thread(
                        self.store.update_plan, task_id, expected_version=body["expected_version"],
                        plan=body["plan"], owner_id=owner_id,
                    )
                else:
                    if set(body) != {"expected_version", "patch"}:
                        return await self._respond(send, 400, {"error": "invalid_body"})
                    task = await asyncio.to_thread(
                        self.store.attach_patch, task_id, expected_version=body["expected_version"],
                        patch=body["patch"], owner_id=owner_id,
                    )
                return await self._respond(send, 200, {"task": self._task(task)})
            if method == "POST" and action in {"submit", "cancel"}:
                body = await self._body(receive)
                if set(body) != {"expected_version"} or isinstance(body["expected_version"], bool) or not isinstance(body["expected_version"], int):
                    return await self._respond(send, 400, {"error": "invalid_body"})
                state = "ready_for_review" if action == "submit" else "cancelled"
                task = await asyncio.to_thread(
                    self.store.transition, task_id, expected_version=body["expected_version"],
                    new_state=state, owner_id=owner_id,
                )
                return await self._respond(send, 200, {"task": self._task(task)})
            if method == "DELETE" and action is None:
                body = await self._body(receive)
                if set(body) != {"expected_version"} or isinstance(body["expected_version"], bool) or not isinstance(body["expected_version"], int):
                    return await self._respond(send, 400, {"error": "invalid_body"})
                await asyncio.to_thread(
                    self.store.delete, task_id, expected_version=body["expected_version"],
                    owner_id=owner_id,
                )
                return await self._respond(send, 204, {})
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except CodingTaskConflict:
            return await self._respond(send, 409, {"error": "version_or_idempotency_conflict"})
        except CodingTaskTransitionError:
            return await self._respond(send, 409, {"error": "invalid_transition"})
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    async def _user(self, scope):
        raw_header = single_authorization_header(scope)
        if raw_header is None:
            return None
        raw = raw_header.decode("latin-1")
        scheme, sep, token = raw.partition(" ")
        if not sep or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    def _headers(scope):
        return {k.lower(): v for k, v in scope.get("headers", [])
                if isinstance(k, bytes) and isinstance(v, bytes)}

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
                raise ValueError("request body too large")
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        raw = b"".join(chunks)
        if not raw:
            raise ValueError("request body required")
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
        return value

    @staticmethod
    def _query(scope):
        raw = scope.get("query_string", b"")
        if not isinstance(raw, bytes) or len(raw) > 1024:
            raise ValueError("query too large")
        parsed = parse_qs(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True)
        if any(len(values) != 1 for values in parsed.values()):
            raise ValueError("duplicate query parameter")
        return {key: values[0] for key, values in parsed.items()}

    @staticmethod
    def _task(task):
        value = {
            "task_id": task.task_id, "goal": task.goal, "workspace": task.workspace,
            "state": task.state, "plan": task.plan, "patch": task.patch,
            "patch_sha256": task.patch_sha256, "review": task.review,
            "created_at": task.created_at, "updated_at": task.updated_at,
            "version": task.version,
        }
        if task.patch is not None:
            value["artifact_assurance"] = {
                "artifact": "patch_proposed",
                "execution": "not_performed",
                "review": "pending_or_recorded_separately",
                "semantic_verification": "not_performed",
                "claim": "A proposed patch is not proof that code was applied, executed, or correct.",
            }
        return value

    @staticmethod
    async def _respond(send, status, payload):
        body = b"" if status == 204 else json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
