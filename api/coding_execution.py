"""Privileged, authenticated coding execution attempt inspection API."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs

from api.auth_headers import single_authorization_header

from core.coding_task_execution import CodingTaskExecutionError, CodingTaskExecutionStore

_PREFIX = "/v1/coding-executions/attempts"
_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_MAX_BODY = 6000
_REQUIRED = frozenset({"coding:attempts:read", "coding:attempts:reconcile"})


class AuthenticatedCodingExecutionAPI:
    """Admin/operator-only API; task ownership is not modeled in the coding-task store."""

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
            if user.role not in {"admin", "operator"} or not _REQUIRED.issubset(user.permissions):
                return await self._respond(send, 403, {"error": "forbidden"})
            method = scope.get("method", "GET").upper()
            if path == _PREFIX and method == "GET":
                query = self._query(scope)
                if set(query) - {"state", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                state = query.get("state")
                limit = self._limit(query.get("limit", "50"))
                attempts = await asyncio.to_thread(self.store.list_attempts, state=state, limit=limit)
                return await self._respond(send, 200, {"attempts": [self._attempt(item) for item in attempts]})
            match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{16,64})(?:/(reconcile|history))?", path)
            if match is None or not _ID.fullmatch(match.group(1)):
                return await self._respond(send, 404, {"error": "not_found"})
            attempt_id, action = match.groups()
            if method == "GET" and action is None:
                attempt = await asyncio.to_thread(self.store.get_attempt, attempt_id)
                history = await asyncio.to_thread(self.store.list_reconciliations, attempt_id)
                return await self._respond(send, 200, {
                    "attempt": self._attempt(attempt),
                    "reconciliations": [self._reconciliation(item) for item in history],
                })
            if method == "POST" and action == "reconcile":
                payload = await self._body(receive)
                if set(payload) - {"resolution", "evidence_reference", "notes"} or "resolution" not in payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(
                    self.store.reconcile_attempt, attempt_id,
                    operator_id=user.user_id, resolution=payload["resolution"],
                    evidence_reference=payload.get("evidence_reference"),
                    notes=payload.get("notes", ""),
                )
                return await self._respond(send, 201, {"reconciliation": self._reconciliation(result)})
            if method == "GET" and action == "history":
                history = await asyncio.to_thread(self.store.list_reconciliations, attempt_id)
                return await self._respond(send, 200, {"reconciliations": [self._reconciliation(item) for item in history]})
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, CodingTaskExecutionError):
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
        return {
            "attempt_id": item.attempt_id, "task_id": item.task_id,
            "patch_sha256": item.patch_sha256, "command_sha256": item.command_sha256,
            "state": item.state, "created_at": item.created_at,
            "updated_at": item.updated_at, "evidence": evidence,
        }

    @staticmethod
    def _reconciliation(item):
        return {
            "reconciliation_id": item.reconciliation_id, "attempt_id": item.attempt_id,
            "operator_id": item.operator_id, "resolution": item.resolution,
            "evidence_reference": item.evidence_reference, "notes": item.notes,
            "created_at": item.created_at,
        }

    @staticmethod
    def _limit(raw):
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,3}", raw):
            raise ValueError("invalid limit")
        value = int(raw)
        if not 1 <= value <= 200:
            raise ValueError("limit out of range")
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
    async def _body(receive):
        data = bytearray()
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                raise ValueError("client disconnected")
            if event.get("type") != "http.request":
                continue
            data.extend(event.get("body", b""))
            if len(data) > _MAX_BODY:
                raise ValueError("request too large")
            if not event.get("more_body", False):
                break
        value = json.loads(data.decode("utf-8") or "{}")
        if not isinstance(value, dict):
            raise ValueError("object required")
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
