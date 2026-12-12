"""Owner-isolated, administrator-authorized MCP execution recovery API."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re

from automation.workflow_approval import AuthenticatedPrincipal
from core.approval_recovery import ApprovalRecoveryScanner

_PREFIX = "/v1/integrations/mcp/recovery"
_CANDIDATE = re.compile(r"^([a-f0-9]{64})/([1-9][0-9]{0,15})$")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


class AuthenticatedMCPRecoveryAPI:
    """Expose only the authenticated owner's MCP recovery candidates."""

    def __init__(self, app, auth_service, scanner: ApprovalRecoveryScanner, receipt_store=None):
        if not isinstance(scanner, ApprovalRecoveryScanner):
            raise TypeError("mcp_recovery_scanner_required")
        if scanner.execution_ledger is None:
            raise ValueError("durable_mcp_execution_ledger_required")
        if receipt_store is not None:
            from core.mcp_provider_receipt_store import SQLiteMCPProviderReceiptStore
            if not isinstance(receipt_store, SQLiteMCPProviderReceiptStore):
                raise TypeError("durable_mcp_provider_receipt_store_required")
        self.app, self.auth, self.scanner = app, auth_service, scanner
        self.receipt_store = receipt_store

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") != "http" or not (
            path == _PREFIX or path.startswith(_PREFIX + "/")
        ):
            await self.app(scope, receive, send)
            return
        try:
            if scope.get("query_string", b""):
                return await self._respond(send, 400, {"error": "invalid_query"})
            token = self._token(scope)
            if token is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            user = await asyncio.to_thread(self.auth.resolve_session, token)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            if getattr(user, "role", None) != "admin":
                return await self._respond(send, 403, {"error": "administrator_required"})
            owner_id = getattr(user, "user_id", None)
            if not isinstance(owner_id, str) or not owner_id.strip():
                return await self._respond(send, 403, {"error": "operator_identity_required"})
            owner_hash = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
            method = scope.get("method", "GET").upper()
            if path == _PREFIX and method == "GET":
                candidates = await asyncio.to_thread(self.scanner.scan)
                visible = [item for item in candidates
                           if item.actor_hash == owner_hash and item.skill_id.startswith("mcp:")]
                return await self._respond(send, 200, {
                    "candidates": [self._public_candidate(item) for item in visible],
                })
            match = _CANDIDATE.fullmatch(path[len(_PREFIX) + 1:]) if path.startswith(_PREFIX + "/") else None
            if match is None:
                return await self._respond(send, 404, {"error": "not_found"})
            if method != "POST":
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            payload = await self._body(receive)
            if not isinstance(payload, dict) or set(payload) != {"decision", "reason"}:
                return await self._respond(send, 400, {"error": "invalid_payload"})
            if not isinstance(payload["decision"], str) or not isinstance(payload["reason"], str):
                return await self._respond(send, 400, {"error": "invalid_payload"})
            evidence_digest = None
            pending_hash, started_text = match.groups()
            started_id = int(started_text)
            candidates = await asyncio.to_thread(self.scanner.scan)
            candidate = next((item for item in candidates
                if item.pending_id_hash == pending_hash
                and item.started_event_id == started_id
                and item.actor_hash == owner_hash
                and item.skill_id.startswith("mcp:")), None)
            if candidate is None:
                return await self._respond(send, 404, {"error": "recovery_candidate_not_found"})
            principal = AuthenticatedPrincipal(
                actor_id=owner_id, session_id=token,
                permissions=frozenset({ApprovalRecoveryScanner.RESOLVE_PERMISSION}),
                role="admin",
            )
            if payload["decision"] in {"executed", "not_executed"}:
                if self.receipt_store is None:
                    return await self._respond(send, 503, {"error": "provider_receipt_store_unavailable"})
                if not isinstance(candidate.execution_id, str) or not isinstance(candidate.call_id, str):
                    return await self._respond(send, 409, {"error": "provider_receipt_correlation_unavailable"})
                receipt = await asyncio.to_thread(
                    self.receipt_store.get_for_execution, owner_id=owner_id,
                    execution_id=candidate.execution_id, call_id=candidate.call_id,
                )
                if receipt is None:
                    return await self._respond(send, 409, {"error": "provider_receipt_not_found"})
                evidence_digest = await asyncio.to_thread(
                    self.scanner.verify_provider_receipt, candidate,
                    decision=payload["decision"], receipt=receipt,
                )
            event_id = await asyncio.to_thread(
                self.scanner.resolve, candidate, principal=principal,
                decision=payload["decision"], reason=payload["reason"],
                provider_receipt_digest=evidence_digest,
            )
            return await self._respond(send, 200, {
                "resolved": True, "resolution_event_id": event_id,
                "decision": payload["decision"],
            })
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "recovery_not_authorized"})
        except RuntimeError as exc:
            if str(exc) == "approval_audit_integrity_check_failed":
                return await self._respond(send, 503, {"error": "audit_integrity_unavailable"})
            return await self._respond(send, 409, {"error": "recovery_conflict"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    @staticmethod
    def _public_candidate(item):
        return {
            "pending_id_hash": item.pending_id_hash,
            "started_event_id": item.started_event_id,
            "started_at": item.started_at,
            "status": item.status,
            "ledger_status": item.ledger_status,
            "ledger_records": list(item.ledger_records),
        }

    @staticmethod
    def _token(scope):
        values = [value for key, value in scope.get("headers", [])
                  if isinstance(key, bytes) and key.lower() == b"authorization"
                  and isinstance(value, bytes)]
        if len(values) != 1:
            return None
        raw = values[0].decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not 20 <= len(token) <= 256:
            return None
        return token

    @staticmethod
    async def _body(receive):
        body = bytearray()
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                raise ValueError("request_disconnected")
            if message.get("type") != "http.request":
                raise ValueError("invalid_request_body")
            body.extend(message.get("body", b""))
            if len(body) > 4096:
                raise ValueError("request_too_large")
            if not message.get("more_body", False):
                break
        return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
