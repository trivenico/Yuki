"""Authenticated, owner-scoped HTTP API for explicit personal memory controls."""
from __future__ import annotations
import asyncio
from core.http_auth import bearer_token_from_scope
import json
import re
from typing import Any
from api.request_body import RequestBodyTooLarge, read_json_object
from companion.memory import MemoryStore
from core.auth import BuiltInAuthService
from core.owner_memory_service import OwnerMemoryService
from core.owner_erasure_fence import OwnerErasureTombstoned

_MAX_BODY_BYTES = 8_000
_CATEGORIES = frozenset({"note", "preference", "lesson"})

class AuthenticatedMemoryAPI:
    """ASGI wrapper; identity is resolved only from a verified bearer session."""
    def __init__(self, app: Any, auth_service: BuiltInAuthService, memory_service: OwnerMemoryService):
        if not callable(app):
            raise TypeError("app must be callable")
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(memory_service, OwnerMemoryService):
            raise TypeError("memory_service must be an OwnerMemoryService")
        self.app, self.auth, self.memory = app, auth_service, memory_service

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            raise RuntimeError("AuthenticatedMemoryAPI supports HTTP ASGI scopes only")
        path, method = scope.get("path", "/"), scope.get("method", "GET").upper()
        if not (path == "/v1/memory" or path.startswith("/v1/memory/")):
            await self.app(scope, receive, send)
            return
        try:
            user = await self._principal(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            if path == "/v1/memory/consent" and method == "GET":
                return await self._respond(send, 200, await asyncio.to_thread(self.memory.status, user))
            if path == "/v1/memory/consent" and method == "PUT":
                payload = await self._body(receive)
                if set(payload) != {"enabled", "confirm"} or type(payload.get("enabled")) is not bool or payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_consent_confirmation_required"})
                result = await asyncio.to_thread(self.memory.set_enabled, user, payload["enabled"])
                return await self._respond(send, 200, result)
            if path == "/v1/memory/contradictions" and method == "GET":
                candidates = await asyncio.to_thread(
                    self.memory.context_for_owner(user.user_id).contradiction_candidates,
                    min_overlap=0.5, limit=50,
                )
                return await self._respond(send, 200, {
                    "candidates": candidates, "requires_human_review": True,
                })
            if path == "/v1/memory/insights" and method == "GET":
                findings = await asyncio.to_thread(self.memory.insights, user, limit=50)
                return await self._respond(send, 200, {"findings": findings, "requires_human_review": True})
            if path == "/v1/memory" and method == "GET":
                entries = await asyncio.to_thread(self.memory.list, user, limit=50)
                return await self._respond(send, 200, {"memories": entries})
            if path == "/v1/memory" and method == "POST":
                payload = await self._body(receive)
                if (set(payload) != {"text", "category"} or not isinstance(payload.get("text"), str)
                        or not payload["text"].strip() or len(payload["text"]) > MemoryStore.MAX_TEXT
                        or not isinstance(payload.get("category"), str) or payload["category"] not in _CATEGORIES):
                    return await self._respond(send, 400, {"error": "invalid_memory"})
                try:
                    item = await asyncio.to_thread(self.memory.remember, user, payload["text"], category=payload["category"])
                except PermissionError:
                    return await self._respond(send, 403, {"error": "memory_consent_required"})
                return await self._respond(send, 201, {"memory": item})
            if path == "/v1/memory" and method == "DELETE":
                payload = await self._body(receive)
                if set(payload) != {"confirm"} or payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_erase_confirmation_required"})
                result = await asyncio.to_thread(self.memory.erase, user)
                return await self._respond(send, 200, result)
            match = re.fullmatch(r"/v1/memory/([0-9a-f]{32})", path)
            if match and method == "DELETE":
                deleted = await asyncio.to_thread(self.memory.forget, user, match.group(1))
                return await self._respond(send, 200 if deleted else 404, {"deleted": deleted})
            known = (
                path in {
                    "/v1/memory", "/v1/memory/consent",
                    "/v1/memory/insights", "/v1/memory/contradictions",
                }
                or re.fullmatch(r"/v1/memory/[0-9a-f]{32}", path) is not None
            )
            return await self._respond(send, 405 if known else 404, {"error": "method_not_allowed" if known else "not_found"})
        except OwnerErasureTombstoned:
            return await self._respond(send, 410, {"error": "account_erasure_in_progress"})
        except RequestBodyTooLarge:
            return await self._respond(send, 413, {"error": "request_too_large"})
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "memory_unavailable"})

    async def _principal(self, scope):
        token = bearer_token_from_scope(scope)
        if token is None:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    async def _body(receive):
        return await read_json_object(receive, _MAX_BODY_BYTES)

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
