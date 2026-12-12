"""Authenticated owner-scoped coding execution history API."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs

from api.auth_headers import single_authorization_header

from core.coding_task_execution import CodingTaskExecutionStore
from core.coding_tasks import CodingTaskStore

_PREFIX = "/v1/my/coding-executions/attempts"
_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class AuthenticatedCodingExecutionHistoryAPI:
    """Expose read-only attempt history for the authenticated task owner."""

    def __init__(self, app, auth_service, store: CodingTaskExecutionStore):
        if not isinstance(store, CodingTaskExecutionStore):
            raise TypeError("store must be a CodingTaskExecutionStore")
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
            owner_hash = CodingTaskStore.owner_digest(user.user_id)
            method = scope.get("method", "GET").upper()
            if path == _PREFIX:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                query = self._query(scope)
                if set(query) - {"state", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                state = query.get("state")
                raw_limit = query.get("limit", "50")
                if state not in {None, "reserved", "completed", "uncertain"}:
                    return await self._respond(send, 400, {"error": "invalid_state"})
                if not re.fullmatch(r"[0-9]{1,3}", raw_limit):
                    return await self._respond(send, 400, {"error": "invalid_limit"})
                limit = int(raw_limit)
                if not 1 <= limit <= 200:
                    return await self._respond(send, 400, {"error": "invalid_limit"})
                attempts = await asyncio.to_thread(
                    self.store.list_attempts_for_owner, owner_hash=owner_hash,
                    state=state, limit=limit,
                )
                return await self._respond(send, 200, {
                    "attempts": [self._attempt(item) for item in attempts]
                })
            match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{16,64})", path)
            if match is None:
                return await self._respond(send, 404, {"error": "not_found"})
            if method != "GET":
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            attempt = await asyncio.to_thread(
                self.store.get_attempt_for_owner, match.group(1), owner_hash=owner_hash
            )
            return await self._respond(send, 200, {"attempt": self._attempt(attempt)})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError):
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
    def _attempt(item):
        evidence = None
        if item.evidence is not None:
            evidence = {
                "run_id": item.evidence.run_id, "task_id": item.evidence.task_id,
                "patch_sha256": item.evidence.patch_sha256,
                "command_sha256": item.evidence.command_sha256,
                "output_sha256": item.evidence.output_sha256,
                "output_bytes": item.evidence.output_bytes,
                "returncode": item.evidence.returncode, "timed_out": item.evidence.timed_out,
                "output_truncated": item.evidence.output_truncated,
                "duration_seconds": item.evidence.duration_seconds,
                "created_at": item.evidence.created_at,
            }
        value = {
            "attempt_id": item.attempt_id, "task_id": item.task_id,
            "patch_sha256": item.patch_sha256, "command_sha256": item.command_sha256,
            "state": item.state, "created_at": item.created_at,
            "updated_at": item.updated_at, "evidence": evidence,
        }
        if evidence is not None:
            value["execution_assurance"] = {
                "execution": "receipt_recorded",
                "evidence_validation": "not_performed_by_this_serializer",
                "semantic_verification": "not_performed",
                "claim": "The receipt records execution metadata and hashes; it does not independently establish output integrity or code correctness.",
            }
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
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
