"""Authenticated ASGI operations API for ambiguous Docker evidence deliveries."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs

from api.auth_headers import single_authorization_header
from core.sandbox_docker_delivery_reconciliation import (
    SQLiteDockerDeliveryReconciliation,
)


_PREFIX = "/v1/sandbox/docker-delivery-reconciliation"
_DELIVERY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{15,127}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")


class _SessionBoundAuthorization:
    """Bind the core service's operator check to this request's resolved session."""

    def __init__(self, user):
        self.user_id = user.user_id
        self.permissions = frozenset(getattr(user, "permissions", ()))

    def authorize(self, *, operator_id: str, action: str) -> bool:
        if operator_id != self.user_id:
            return False
        if action == "sandbox.delivery_receipts.inspect":
            return bool({"agents:read", "agents:manage"} & self.permissions)
        if action == "sandbox.delivery_receipts.reconcile":
            return "agents:manage" in self.permissions
        return False


class AuthenticatedDockerDeliveryReconciliationAPI:
    """Expose read/review operations; never accept evidence or change receipt state."""

    def __init__(self, app, auth_service, *, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("sandbox_delivery_database_path_required")
        self.app = app
        self.auth = auth_service
        self.database_path = database_path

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
            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            operator_id = getattr(user, "user_id", None)
            if not isinstance(operator_id, str) or not operator_id.strip():
                return await self._respond(send, 403, {"error": "operator_identity_required"})
            permissions = frozenset(getattr(user, "permissions", ()))
            if not ({"agents:read", "agents:manage"} & permissions):
                return await self._respond(send, 403, {"error": "forbidden"})
            service = SQLiteDockerDeliveryReconciliation(
                database_path=self.database_path,
                authorization=_SessionBoundAuthorization(user),
            )
            method = scope.get("method", "GET").upper()

            if path == _PREFIX:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"limit"} or any(len(v) != 1 for v in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                limit = int(query.get("limit", ["100"])[0])
                items = await asyncio.to_thread(
                    service.list_unresolved, operator_id=operator_id, limit=limit,
                )
                return await self._respond(send, 200, {
                    "unresolved": [{
                        "certificate_sha256": item.certificate_sha256,
                        "delivery_id": item.delivery_id,
                        "envelope_sha256": item.envelope_sha256,
                        "status": item.status,
                        "created_at_unix": item.created_at_unix,
                        "updated_at_unix": item.updated_at_unix,
                    } for item in items],
                })

            if path == _PREFIX + "/decision":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                payload = await self._read_json(receive, send, limit=8192)
                if payload is None:
                    return
                if not isinstance(payload, dict) or set(payload) != {
                    "certificate_sha256", "delivery_id", "decision", "reason",
                }:
                    return await self._respond(send, 400, {"error": "invalid_payload"})
                certificate, delivery_id = payload["certificate_sha256"], payload["delivery_id"]
                if (type(certificate) is not str or not _SHA256.fullmatch(certificate)
                        or type(delivery_id) is not str or not _DELIVERY_ID.fullmatch(delivery_id)
                        or type(payload["decision"]) is not str
                        or type(payload["reason"]) is not str):
                    return await self._respond(send, 400, {"error": "invalid_payload"})
                snapshot = await asyncio.to_thread(
                    service.get_unresolved, operator_id=operator_id,
                    certificate_sha256=certificate, delivery_id=delivery_id,
                )
                if snapshot is None:
                    return await self._respond(send, 404, {"error": "unresolved_delivery_not_found"})
                event_id = await asyncio.to_thread(
                    service.record_decision, operator_id=operator_id, delivery=snapshot,
                    decision=payload["decision"], reason=payload["reason"],
                )
                return await self._respond(send, 201, {"review_event_id": event_id})

            history = re.fullmatch(
                re.escape(_PREFIX) + r"/([a-f0-9]{64})/([A-Za-z0-9][A-Za-z0-9_.:-]{15,127})/history",
                path,
            )
            if history:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"limit"} or any(len(v) != 1 for v in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                limit = int(query.get("limit", ["100"])[0])
                events = await asyncio.to_thread(
                    service.list_decisions, operator_id=operator_id,
                    certificate_sha256=history.group(1), delivery_id=history.group(2),
                    limit=limit,
                )
                return await self._respond(send, 200, {"review_events": list(events)})

            verification = re.fullmatch(
                re.escape(_PREFIX) + r"/([a-f0-9]{64})/([A-Za-z0-9][A-Za-z0-9_.:-]{15,127})/verification",
                path,
            )
            if verification:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                evidence = await asyncio.to_thread(
                    service.get_verification_evidence, operator_id=operator_id,
                    certificate_sha256=verification.group(1), delivery_id=verification.group(2),
                )
                if evidence is None:
                    return await self._respond(send, 404, {"error": "verification_evidence_not_found"})
                return await self._respond(send, 200, {"verification_evidence": evidence})

            if path == _PREFIX + "/audit/verify":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                valid = await asyncio.to_thread(
                    service.verify_audit_chain, operator_id=operator_id,
                )
                return await self._respond(send, 200, {"audit_chain_valid": valid})

            return await self._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "forbidden"})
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
    async def _read_json(receive, send, *, limit):
        body = bytearray()
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                continue
            body.extend(message.get("body", b""))
            if len(body) > limit:
                await AuthenticatedDockerDeliveryReconciliationAPI._respond(
                    send, 413, {"error": "request_too_large"},
                )
                return None
            if not message.get("more_body", False):
                break
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate_json_key")
                result[key] = value
            return result
        try:
            return json.loads(body.decode("utf-8"), object_pairs_hook=unique_pairs)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            await AuthenticatedDockerDeliveryReconciliationAPI._respond(
                send, 400, {"error": "invalid_json"},
            )
            return None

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
