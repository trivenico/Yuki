"""Authenticated read-only access to owner-scoped inference performance aggregates."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs

from core.http_auth import bearer_token_from_scope
from evaluation.inference_metrics import InferenceMetricsStore

_PREFIX = "/v1/inference/metrics/"
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_MAX_QUERY = 128


class AuthenticatedInferenceMetricsAPI:
    """Expose aggregate metrics for the authenticated owner, never raw records."""

    def __init__(self, app, auth_service, store: InferenceMetricsStore):
        if not isinstance(store, InferenceMetricsStore):
            raise TypeError("store must be an InferenceMetricsStore")
        self.app = app
        self.auth = auth_service
        self.store = store

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not path.startswith(_PREFIX):
            await self.app(scope, receive, send)
            return
        if scope.get("method", "GET").upper() != "GET":
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        try:
            digest = path[len(_PREFIX):]
            if not _DIGEST.fullmatch(digest):
                return await self._respond(send, 404, {"error": "not_found"})
            query_raw = scope.get("query_string", b"")
            if not isinstance(query_raw, bytes) or len(query_raw) > _MAX_QUERY:
                return await self._respond(send, 400, {"error": "invalid_query"})
            query = (parse_qs(query_raw.decode("ascii"), keep_blank_values=True, strict_parsing=True)
                     if query_raw else {})
            if set(query) - {"limit"} or any(len(values) != 1 for values in query.values()):
                return await self._respond(send, 400, {"error": "invalid_query"})
            limit = 1000
            if "limit" in query:
                raw_limit = query["limit"][0]
                if not re.fullmatch(r"[0-9]{1,5}", raw_limit):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                limit = int(raw_limit)
            if not 1 <= limit <= 10_000:
                return await self._respond(send, 400, {"error": "invalid_query"})
            token = bearer_token_from_scope(scope)
            if token is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            user = await asyncio.to_thread(self.auth.resolve_session, token)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            summary = await asyncio.to_thread(
                self.store.summary, actor_id=user.user_id, model_digest=digest, limit=limit,
            )
            summary.pop("records", None)
            return await self._respond(send, 200, {"metrics": summary})
        except PermissionError:
            return await self._respond(send, 403, {"error": "forbidden"})
        except (ValueError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_query"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
