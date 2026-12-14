"""Authenticated owner-scoped API for consent-gated learning signals."""
from __future__ import annotations

import asyncio
import json
import re

from learning.consent import OwnerLearningService
from learning.insight_engine import analyze_experience_summary

_PREFIX = "/v1/learning"
_MAX_BODY_BYTES = 4096


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("non_finite_json_constant")


class AuthenticatedLearningAPI:
    """Expose consent and aggregate-only learning operations for the current user."""

    def __init__(self, app, auth_service, root):
        if not callable(getattr(auth_service, "resolve_session", None)):
            raise TypeError("auth_service must provide resolve_session()")
        from pathlib import Path
        from core.portable_paths import ensure_private_directory

        self.app = app
        self.auth = auth_service
        self.root = ensure_private_directory(Path(root).expanduser().absolute())

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if path != _PREFIX and not path.startswith(_PREFIX + "/"):
            return await self.app(scope, receive, send)
        user = await self._user(scope)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        method = scope.get("method", "GET").upper()
        service = OwnerLearningService(self.root, user.user_id)
        try:
            if path == _PREFIX + "/consent" and method == "GET":
                status = await asyncio.to_thread(service.status)
                return await self._respond(send, 200, {"consent": status})
            if path == _PREFIX + "/consent" and method == "PUT":
                body = await self._body(receive)
                if set(body) != {"scope", "enabled", "confirm"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if body["scope"] not in {"local_learning", "model_training"}:
                    return await self._respond(send, 400, {"error": "invalid_scope"})
                if type(body["enabled"]) is not bool or body["confirm"] is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                status = await asyncio.to_thread(
                    service.set_consent, body["scope"], body["enabled"]
                )
                return await self._respond(send, 200, {"consent": status})
            if path == _PREFIX + "/summary" and method == "GET":
                summary = await asyncio.to_thread(service.summary)
                return await self._respond(send, 200, {"summary": summary})
            if path == _PREFIX + "/insights" and method == "GET":
                summary = await asyncio.to_thread(service.summary)
                insights = analyze_experience_summary(summary)
                from dataclasses import asdict
                return await self._respond(send, 200, {
                    "mode": "deterministic_advisory",
                    "execution_enabled": False,
                    "insights": [asdict(item) for item in insights],
                })
            if path == _PREFIX + "/history" and method == "DELETE":
                body = await self._body(receive)
                if set(body) != {"confirm"} or body["confirm"] is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                await asyncio.to_thread(service.delete_history)
                return await self._respond(send, 200, {"deleted": True})
            if path in {
                _PREFIX + "/consent", _PREFIX + "/summary",
                _PREFIX + "/insights", _PREFIX + "/history",
            }:
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_learning_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "learning_unavailable"})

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
        chunks, size, count = [], 0, 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                raise ValueError("client_disconnected")
            if message.get("type") != "http.request":
                continue
            chunk = message.get("body", b"")
            if not isinstance(chunk, bytes):
                raise ValueError("request_chunk_invalid")
            count += 1
            size += len(chunk)
            if count > 16 or size > _MAX_BODY_BYTES:
                raise ValueError("request_body_too_large")
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        value = json.loads(
            b"".join(chunks).decode("utf-8"),
            object_pairs_hook=_unique_object, parse_constant=_reject_constant,
        )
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
