"""Authenticated owner/device API for the bounded paired-device task queue.

Browser sessions and paired-device credentials are separate principals. Owner
identity is always resolved from the browser session; device identity is
resolved from the device bearer token by DeviceTaskQueue.
"""
from __future__ import annotations

import asyncio
import json
import re

from core.device_task_queue import DeviceTaskQueue

_MAX_BODY = 70_000
_TASK_ID = re.compile(r"^[0-9a-f]{32}$")


class AuthenticatedDeviceTaskAPI:
    """Expose enqueue/read/cancel to owners and claim/complete to paired devices."""

    def __init__(self, app, auth_service, queue: DeviceTaskQueue):
        if not isinstance(queue, DeviceTaskQueue):
            raise TypeError("queue must be a DeviceTaskQueue")
        self.app = app
        self.auth = auth_service
        self.queue = queue

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not scope.get("path", "").startswith("/v1/device-tasks"):
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        try:
            if path == "/v1/device-tasks/claim" and method == "POST":
                token = self._bearer(scope)
                if token is None:
                    return await self._respond(send, 401, {"error": "device_authentication_required"})
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    task = await asyncio.to_thread(self.queue.claim_next, token)
                except PermissionError:
                    return await self._respond(send, 401, {"error": "invalid_device_credential"})
                if task is None:
                    return await self._respond(send, 200, {"task": None})
                return await self._respond(send, 200, {"task": {
                    "task_id": task.task_id,
                    "task_kind": task.task_kind,
                    "required_capability": task.required_capability,
                    "payload": task.payload,
                    "lease_expires_at": task.lease_expires_at,
                    "lease_token": task.lease_token,
                }})

            completion = re.fullmatch(r"/v1/device-tasks/([0-9a-f]{32})/complete", path)
            if completion and method == "POST":
                token = self._bearer(scope)
                if token is None:
                    return await self._respond(send, 401, {"error": "device_authentication_required"})
                payload = await self._body(receive)
                if set(payload) not in ({"lease_token", "result"}, {"lease_token", "error_code"}):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    task = await asyncio.to_thread(
                        self.queue.complete_task, token, completion.group(1),
                        lease_token=payload["lease_token"],
                        result=payload.get("result"),
                        error_code=payload.get("error_code"),
                    )
                except PermissionError as exc:
                    code = "invalid_device_credential" if str(exc) == "invalid_device_credential" else "capability_not_authorized"
                    status = 401 if code == "invalid_device_credential" else 403
                    return await self._respond(send, status, {"error": code})
                except LookupError:
                    return await self._respond(send, 404, {"error": "not_found"})
                except ValueError:
                    return await self._respond(send, 409, {"error": "lease_rejected"})
                return await self._respond(send, 200, {"task": task.public_dict()})

            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

            if path == "/v1/device-tasks" and method == "POST":
                payload = await self._body(receive)
                required = {"task_kind", "required_capability", "target_mode", "payload", "idempotency_key"}
                optional = {"device_id"}
                if not required.issubset(payload) or set(payload) - required - optional:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    task = await asyncio.to_thread(
                        self.queue.create_task, user.user_id,
                        task_kind=payload["task_kind"],
                        required_capability=payload["required_capability"],
                        target_mode=payload["target_mode"],
                        payload=payload["payload"],
                        idempotency_key=payload["idempotency_key"],
                        device_id=payload.get("device_id"),
                    )
                except PermissionError:
                    return await self._respond(send, 404, {"error": "device_not_found"})
                return await self._respond(send, 201, {"task": task.public_dict()})

            if path == "/v1/device-tasks" and method == "GET":
                tasks = await asyncio.to_thread(self.queue.list_tasks, user.user_id)
                return await self._respond(send, 200, {"tasks": [task.public_dict() for task in tasks]})

            match = re.fullmatch(r"/v1/device-tasks/([0-9a-f]{32})(/cancel)?", path)
            if match and method == "GET" and not match.group(2):
                task = await asyncio.to_thread(self.queue.get_task, user.user_id, match.group(1))
                return await self._respond(send, 200 if task else 404,
                                           {"task": task.public_dict()} if task else {"error": "not_found"})
            if match and method == "POST" and match.group(2) == "/cancel":
                cancelled = await asyncio.to_thread(
                    self.queue.cancel_task, user.user_id, match.group(1)
                )
                return await self._respond(send, 200 if cancelled else 404,
                                           {"cancelled": True} if cancelled else {"error": "not_found"})
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, KeyError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    async def _user(self, scope):
        token = self._bearer(scope)
        if token is None:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    def _bearer(scope):
        headers = {k.lower(): v for k, v in scope.get("headers", [])
                   if isinstance(k, bytes) and isinstance(v, bytes)}
        raw = headers.get(b"authorization", b"").decode("latin-1")
        scheme, sep, token = raw.partition(" ")
        if not sep or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return token

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                raise ValueError("client disconnected")
            if event.get("type") != "http.request":
                continue
            chunks.extend(event.get("body", b""))
            if len(chunks) > _MAX_BODY:
                raise ValueError("request body too large")
            if not event.get("more_body", False):
                break
        def unique_object(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("duplicate JSON object key")
                value[key] = item
            return value

        def reject_constant(value):
            raise ValueError("non-standard JSON constant")

        value = json.loads(
            chunks.decode("utf-8") or "{}",
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
        )
        if not isinstance(value, dict):
            raise ValueError("request body must be an object")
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
