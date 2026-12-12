"""Administrator-only API for explicit approval execution recovery decisions."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re

from api.auth_headers import single_authorization_header
from automation.workflow_approval import AuthenticatedPrincipal
from core.approval_recovery import ApprovalRecoveryScanner

_PREFIX = "/v1/approval-recovery"
_CANDIDATE = re.compile(r"^([a-f0-9]{64})/([1-9][0-9]{0,15})$")


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


class AuthenticatedApprovalRecoveryAPI:
    """Expose opaque recovery candidates and append-only operator resolutions."""

    def __init__(self, app, auth_service, scanner: ApprovalRecoveryScanner):
        if not isinstance(scanner, ApprovalRecoveryScanner):
            raise TypeError("approval_recovery_scanner_invalid")
        self.app, self.auth, self.scanner = app, auth_service, scanner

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
                candidates = await asyncio.to_thread(self.scanner.scan)
                return await self._respond(send, 200, {
                    "candidates": [{
                        "pending_id_hash": item.pending_id_hash,
                        "skill_id": item.skill_id,
                        "started_event_id": item.started_event_id,
                        "started_at": item.started_at,
                        "status": item.status,
                        "ledger_status": item.ledger_status,
                        "ledger_records": list(item.ledger_records),
                    } for item in candidates],
                })
            match = _CANDIDATE.fullmatch(path[len(_PREFIX) + 1:]) if path.startswith(_PREFIX + "/") else None
            if match and method == "POST":
                principal = self._principal(scope, user)
                if principal is None:
                    return await self._respond(send, 403, {"error": "recovery_permission_required"})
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
                pending_hash, started_text = match.groups()
                started_id = int(started_text)
                candidates = await asyncio.to_thread(self.scanner.scan)
                candidate = next((item for item in candidates
                    if item.pending_id_hash == pending_hash and item.started_event_id == started_id), None)
                if candidate is None:
                    return await self._respond(send, 404, {"error": "recovery_candidate_not_found"})
                event_id = await asyncio.to_thread(
                    self.scanner.resolve, candidate, principal=principal,
                    decision=payload["decision"], reason=payload["reason"],
                )
                return await self._respond(send, 200, {
                    "resolved": True, "resolution_event_id": event_id,
                    "decision": payload["decision"],
                })
            if path == _PREFIX or match:
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except RuntimeError as exc:
            if str(exc) == "approval_audit_integrity_check_failed":
                return await self._respond(send, 503, {"error": "audit_integrity_unavailable"})
            return await self._respond(send, 409, {"error": "recovery_conflict"})
        except PermissionError:
            return await self._respond(send, 409, {"error": "recovery_conflict"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    def _principal(scope, user):
        """Build a non-secret principal from the already authenticated bearer session."""
        if getattr(user, "role", None) != "admin":
            return None
        actor_id = getattr(user, "user_id", None)
        permissions = getattr(user, "permissions", None)
        if (not isinstance(actor_id, str) or not actor_id.strip()
                or not isinstance(permissions, frozenset)
                or "approval:recovery:resolve" not in permissions):
            return None
        raw_header = single_authorization_header(scope)
        if raw_header is None:
            return None
        raw = raw_header.decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None
        session_id = hashlib.sha256(token.encode("utf-8")).hexdigest()
        return AuthenticatedPrincipal(
            actor_id=actor_id, session_id=session_id,
            permissions=permissions, role="admin",
        )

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
