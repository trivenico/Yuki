"""Administrator-only API for task tool execution recovery."""
from __future__ import annotations

import asyncio
import json
import re

from api.auth_headers import single_authorization_header
from core.task_tool_recovery import TaskToolRecoveryService, TaskToolRecoveryError

_PREFIX = "/v1/task-tool-recovery"
_CANDIDATE = re.compile(r"^([A-Za-z0-9_-]{1,128})/([a-f0-9]{64})$")


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


class AuthenticatedTaskToolRecoveryAPI:
    """Expose opaque candidates and audited decisions; identity comes from session."""

    def __init__(self, app, auth_service, recovery: TaskToolRecoveryService):
        if not isinstance(recovery, TaskToolRecoveryService):
            raise TypeError("task_tool_recovery_service_invalid")
        self.app, self.auth, self.recovery = app, auth_service, recovery

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") != "http" or not (path == _PREFIX or path.startswith(_PREFIX + "/")):
            await self.app(scope, receive, send)
            return
        try:
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            if getattr(user, "role", None) != "admin":
                return await self._respond(send, 403, {"error": "administrator_required"})
            if scope.get("query_string", b""):
                return await self._respond(send, 400, {"error": "invalid_query"})
            method = scope.get("method", "GET").upper()
            if path == _PREFIX and method == "GET":
                candidates = await asyncio.to_thread(self.recovery.scan, limit=100)
                return await self._respond(send, 200, {"candidates": list(candidates)})
            match = _CANDIDATE.fullmatch(path[len(_PREFIX) + 1:]) if path.startswith(_PREFIX + "/") else None
            if match and method == "POST":
                operator_id = getattr(user, "user_id", None)
                if not isinstance(operator_id, str) or not operator_id.strip():
                    return await self._respond(send, 403, {"error": "operator_identity_required"})
                body = bytearray()
                while True:
                    message = await receive()
                    if message.get("type") == "http.disconnect":
                        return
                    if message.get("type") != "http.request":
                        raise ValueError("invalid_request_body_stream")
                    body.extend(message.get("body", b""))
                    if len(body) > 4096:
                        return await self._respond(send, 413, {"error": "request_too_large"})
                    if not message.get("more_body", False):
                        break
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
                if not isinstance(payload, dict) or set(payload) != {"decision", "reason"}:
                    return await self._respond(send, 400, {"error": "invalid_payload"})
                if not isinstance(payload["decision"], str) or not isinstance(payload["reason"], str):
                    return await self._respond(send, 400, {"error": "invalid_payload"})
                task_id, execution_id = match.groups()
                candidates = await asyncio.to_thread(self.recovery.scan, limit=1000)
                candidate = next((item for item in candidates
                    if item["task_id"] == task_id and item["execution_id"] == execution_id), None)
                if candidate is None:
                    return await self._respond(send, 404, {"error": "recovery_candidate_not_found"})
                result = await asyncio.to_thread(
                    self.recovery.resolve, candidate, operator_id=operator_id,
                    decision=payload["decision"], reason=payload["reason"],
                )
                return await self._respond(send, 200, result)
            if path == _PREFIX or match:
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except TaskToolRecoveryError as exc:
            if str(exc) in {
                "task_tool_audit_integrity_check_failed",
                "execution_ledger_integrity_check_failed",
                "execution_ledger_commit_verification_failed",
                "recovery_audit_commit_verification_failed",
                "recovery_audit_commit_mismatch",
                "recovery_audit_identity_mismatch",
                "recovery_audit_without_execution_fence",
                "recovery_audit_receipt_pending_reconciliation",
                "recovery_audit_receipt_mismatch",
                "ledger_result_not_verified",
                "ledger_result_identity_mismatch",
                "execution_fenced_but_audit_incomplete",
                "recovery_audit_write_failed",
            }:
                return await self._respond(send, 503, {"error": "recovery_evidence_unavailable"})
            return await self._respond(send, 409, {"error": "recovery_conflict"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    async def _user(self, scope):
        raw_header = single_authorization_header(scope)
        if raw_header is None:
            return None
        raw = raw_header.decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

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
