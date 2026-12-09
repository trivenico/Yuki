"""Authenticated owner-scoped memory management API.

Owner identity is derived only from the verified session. Audit events contain
opaque digests and operation metadata, never memory text or encryption material.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from companion.memory_consent import MemoryConsentError
from urllib.parse import parse_qs


from api.auth_headers import single_authorization_header

_PREFIX = "/v1/memory"
_MAX_BODY = 8_192


class AuthenticatedMemoryManagementAPI:
    """Expose explicit, bounded memory operations for the authenticated owner."""

    def __init__(self, app, auth_service, memory_for_owner, audit_store):
        if not callable(memory_for_owner):
            raise TypeError("memory_for_owner must be callable")
        if not callable(getattr(audit_store, "append", None)):
            raise TypeError("audit_store must provide append-only audit")
        self.app, self.auth, self.memory_for_owner, self.audit = app, auth_service, memory_for_owner, audit_store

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
            owner_id = getattr(user, "user_id", None) or getattr(user, "id", None)
            if not isinstance(owner_id, str) or not owner_id.strip():
                return await self._respond(send, 403, {"error": "owner_identity_required"})
            memory = await asyncio.to_thread(self.memory_for_owner, owner_id)
            method = scope.get("method", "GET").upper()
            operation, memory_id = self._route(path)
            if operation is None:
                return await self._respond(send, 404, {"error": "not_found"})
            if operation == "list":
                if method == "POST":
                    body = await self._body(receive)
                    allowed = {"text", "category", "importance", "expires_at", "confidence", "claim_key", "claim_value"}
                    if not isinstance(body, dict) or set(body) - allowed or not isinstance(body.get("text"), str):
                        return await self._respond(send, 400, {"error": "invalid_memory"})
                    if ("claim_key" in body) != ("claim_value" in body):
                        return await self._respond(send, 400, {"error": "incomplete_structured_claim"})
                    category = body.get("category", "note")
                    if category not in {"note", "preference", "lesson"}:
                        return await self._respond(send, 400, {"error": "invalid_category"})
                    await self._audit(owner_id, "remember", "started", {
                        "category": category,
                        "structured_claim_present": "claim_key" in body,
                        "text_digest": self._digest(body["text"]),
                    })
                    entry = await asyncio.to_thread(
                        memory.remember,
                        body["text"],
                        category=category,
                        importance=body.get("importance", 0.5),
                        expires_at=body.get("expires_at"),
                        confidence=body.get("confidence"),
                        claim_key=body.get("claim_key"),
                        claim_value=body.get("claim_value"),
                    )
                    await self._audit(owner_id, "remember", "completed", {
                        "category": category,
                        "structured_claim_present": "claim_key" in body,
                        "memory_id_digest": self._digest(entry["id"]),
                    })
                    return await self._respond(send, 201, {"memory": entry})
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"limit"} or any(len(v) != 1 for v in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                try:
                    limit = int(query.get("limit", ["50"])[0])
                    entries = await asyncio.to_thread(memory.list_memories, limit=limit)
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_limit"})
                await self._audit(owner_id, "list", "completed", {"entry_count": len(entries)})
                return await self._respond(send, 200, {"memories": entries})
            if operation == "retention_policy":
                if method == "GET":
                    policy = await asyncio.to_thread(memory.get_retention_policy)
                    await self._audit(owner_id, "retention_policy_read", "completed", {})
                    return await self._respond(send, 200, policy)
                if method == "PUT":
                    body = await self._body(receive)
                    if (not isinstance(body, dict) or set(body) != {"category", "days"}
                            or body.get("category") not in {"note", "preference", "lesson"}
                            or (body.get("days") is not None and
                                (type(body.get("days")) is not int or not 1 <= body["days"] <= 3650))):
                        return await self._respond(send, 400, {"error": "invalid_retention_policy"})
                    policy = await asyncio.to_thread(memory.set_retention_policy, body["category"], body["days"])
                    await self._audit(owner_id, "retention_policy_update", "completed", {
                        "category": body["category"], "days": body["days"],
                    })
                    return await self._respond(send, 200, policy)
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            if operation == "retention_pin":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                body = await self._body(receive)
                if not isinstance(body, dict) or set(body) != {"pinned"} or type(body["pinned"]) is not bool:
                    return await self._respond(send, 400, {"error": "invalid_retention_pin"})
                await self._audit(owner_id, "retention_pin", "started", {
                    "memory_id_digest": self._digest(memory_id), "pinned": body["pinned"],
                })
                updated = await asyncio.to_thread(memory.set_retention_pinned, memory_id, body["pinned"])
                if updated is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                await self._audit(owner_id, "retention_pin", "completed", {
                    "memory_id_digest": self._digest(memory_id), "pinned": body["pinned"],
                })
                return await self._respond(send, 200, {
                    "memory_id": memory_id, "retention_pinned": body["pinned"],
                })
            if operation == "retention":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                statuses = await asyncio.to_thread(memory.retention_status)
                await self._audit(owner_id, "retention_preview", "completed", {
                    "entry_count": len(statuses),
                    "expired_count": sum(item["status"] == "expired" for item in statuses),
                })
                return await self._respond(send, 200, {"entries": statuses})
            if operation == "retention_cleanup":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                body = await self._body(receive)
                if (not isinstance(body, dict) or set(body) != {"memory_ids", "confirmation"}
                        or body.get("confirmation") != "DELETE_EXPIRED_MEMORIES"
                        or not isinstance(body.get("memory_ids"), list)):
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                memory_ids = body["memory_ids"]
                if (not 1 <= len(memory_ids) <= 200
                        or any(not isinstance(item, str) or not item or len(item) > 128 for item in memory_ids)
                        or len(set(memory_ids)) != len(memory_ids)):
                    return await self._respond(send, 400, {"error": "invalid_memory_selection"})
                digests = [self._digest(item) for item in memory_ids]
                await self._audit(owner_id, "retention_cleanup", "started", {
                    "selected_count": len(memory_ids), "memory_id_digests": digests,
                })
                result = await asyncio.to_thread(memory.delete_expired, memory_ids)
                await self._audit(owner_id, "retention_cleanup", "completed", {
                    "deleted_count": len(result["deleted_ids"]),
                    "skipped_count": len(result["skipped_ids"]),
                    "memory_id_digests": digests,
                })
                return await self._respond(send, 200, {
                    "deleted_count": len(result["deleted_ids"]),
                    "skipped_count": len(result["skipped_ids"]),
                })
            if operation == "review":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"limit"} or any(len(v) != 1 for v in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                try:
                    limit = int(query.get("limit", ["100"])[0])
                    candidates = await asyncio.to_thread(memory.review_candidates, limit=limit)
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_limit"})
                await self._audit(owner_id, "review_candidates", "completed", {
                    "duplicate_count": len(candidates["duplicates"]),
                    "contradiction_count": len(candidates["contradictions"]),
                })
                return await self._respond(send, 200, candidates)
            if operation == "review_history":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                query = parse_qs(scope.get("query_string", b"").decode("ascii", "strict"))
                if set(query) - {"limit"} or any(len(v) != 1 for v in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_query"})
                try:
                    limit = int(query.get("limit", ["100"])[0])
                    history = await asyncio.to_thread(memory.review_dismissal_history, limit=limit)
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_limit"})
                await self._audit(owner_id, "review_dismissal_history", "completed", {"entry_count": len(history)})
                return await self._respond(send, 200, {"history": history})
            if operation == "dismiss":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                body = await self._body(receive)
                if body:
                    return await self._respond(send, 400, {"error": "invalid_dismissal"})
                left_id, right_id = memory_id
                pair = await asyncio.to_thread(memory.inspect_pair, left_id, right_id)
                if pair is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                await self._audit(owner_id, "dismiss_review_suggestion", "started", {
                    "left_id_digest": self._digest(left_id), "right_id_digest": self._digest(right_id),
                })
                changed = await asyncio.to_thread(memory.dismiss_review_pair, left_id, right_id)
                await self._audit(owner_id, "dismiss_review_suggestion", "completed", {
                    "left_id_digest": self._digest(left_id), "right_id_digest": self._digest(right_id),
                    "already_dismissed": not changed,
                })
                return await self._respond(send, 200, {"dismissed": True, "scope": "owner_persistent"})
            if operation == "restore":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                body = await self._body(receive)
                if body:
                    return await self._respond(send, 400, {"error": "invalid_restoration"})
                left_id, right_id = memory_id
                pair = await asyncio.to_thread(memory.inspect_pair, left_id, right_id)
                if pair is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                await self._audit(owner_id, "restore_review_suggestion", "started", {
                    "left_id_digest": self._digest(left_id), "right_id_digest": self._digest(right_id),
                })
                changed = await asyncio.to_thread(memory.restore_review_pair, left_id, right_id)
                await self._audit(owner_id, "restore_review_suggestion", "completed", {
                    "left_id_digest": self._digest(left_id), "right_id_digest": self._digest(right_id),
                    "was_dismissed": changed,
                })
                return await self._respond(send, 200, {"restored": changed, "scope": "owner_persistent"})
            if operation == "inspect":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                left_id, right_id = memory_id
                await self._audit(owner_id, "inspect_pair", "started", {
                    "left_id_digest": self._digest(left_id), "right_id_digest": self._digest(right_id),
                })
                pair = await asyncio.to_thread(memory.inspect_pair, left_id, right_id)
                # The audit ledger has a closed outcome vocabulary. A missing
                # owner-scoped pair is a completed read with found=false, not a
                # new outcome value that would make the privacy-preserving 404
                # path fail as an invalid audit event.
                await self._audit(owner_id, "inspect_pair", "completed", {
                    "left_id_digest": self._digest(left_id),
                    "right_id_digest": self._digest(right_id),
                    "found": pair is not None,
                })
                if pair is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                return await self._respond(send, 200, {"memories": list(pair)})
            if operation == "export":
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                payload = await asyncio.to_thread(memory.export_json)
                document = json.loads(payload.decode("utf-8"))
                await self._audit(owner_id, "export", "completed", {"entry_count": len(document["memories"]), "bytes": len(payload)})
                return await self._respond(send, 200, document)
            if operation == "consent":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                body = await self._body(receive)
                if not isinstance(body, dict) or set(body) - {"enabled", "context_enabled"} or type(body.get("enabled")) is not bool:
                    return await self._respond(send, 400, {"error": "invalid_consent"})
                if "context_enabled" in body and type(body["context_enabled"]) is not bool:
                    return await self._respond(send, 400, {"error": "invalid_consent"})
                if body.get("context_enabled", False) and not body["enabled"]:
                    return await self._respond(send, 400, {"error": "memory_write_consent_required"})
                await self._audit(owner_id, "consent", "started", {"enabled": body["enabled"], "context_enabled": bool(body.get("context_enabled", False))})
                if body["enabled"]:
                    await asyncio.to_thread(memory.enable)
                else:
                    await asyncio.to_thread(memory.disable)
                if body.get("context_enabled", False):
                    await asyncio.to_thread(memory.enable_context)
                elif "context_enabled" in body or not body["enabled"]:
                    await asyncio.to_thread(memory.disable_context)
                await self._audit(owner_id, "consent", "completed", {"enabled": body["enabled"], "context_enabled": bool(body.get("context_enabled", False))})
                return await self._respond(send, 200, {"enabled": memory.enabled, "context_enabled": memory.context_enabled})
            if operation == "correct":
                if method != "PATCH":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                body = await self._body(receive)
                if not isinstance(body, dict) or set(body) - {"text", "category"} or not isinstance(body.get("text"), str):
                    return await self._respond(send, 400, {"error": "invalid_memory"})
                category = body.get("category", "note")
                await self._audit(owner_id, "correct", "started", {"memory_id_digest": self._digest(memory_id)})
                updated = await asyncio.to_thread(memory.correct, memory_id, body["text"], category=category)
                await self._audit(owner_id, "correct", "completed" if updated else "failed", {"memory_id_digest": self._digest(memory_id)})
                if updated is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                return await self._respond(send, 200, {"memory": updated})
            if operation == "confirm":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                body = await self._body(receive)
                if body:
                    return await self._respond(send, 400, {"error": "invalid_confirmation"})
                await self._audit(owner_id, "confirm", "started", {"memory_id_digest": self._digest(memory_id)})
                confirmed = await asyncio.to_thread(memory.confirm, memory_id)
                await self._audit(owner_id, "confirm", "completed" if confirmed else "failed", {"memory_id_digest": self._digest(memory_id)})
                if confirmed is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                return await self._respond(send, 200, {"memory": confirmed})
            if operation == "delete":
                if method != "DELETE":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                await self._audit(owner_id, "delete", "started", {"memory_id_digest": self._digest(memory_id)})
                deleted = await asyncio.to_thread(memory.forget, memory_id)
                await self._audit(owner_id, "delete", "completed" if deleted else "failed", {"memory_id_digest": self._digest(memory_id)})
                return await self._respond(send, 200 if deleted else 404, {"deleted": deleted})
            if operation == "clear":
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                body = await self._body(receive)
                if not isinstance(body, dict) or set(body) != {"confirmation"} or body.get("confirmation") != "DELETE_ALL_MEMORIES":
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                await self._audit(owner_id, "clear", "started", {"confirmation": "explicit"})
                count = await asyncio.to_thread(memory.clear)
                await self._audit(owner_id, "clear", "completed", {"deleted_count": count})
                return await self._respond(send, 200, {"deleted_count": count})
            return await self._respond(send, 404, {"error": "not_found"})
        except ValueError:
            return await self._respond(send, 400, {"error": "invalid_request"})
        except MemoryConsentError:
            return await self._respond(send, 403, {"error": "memory_write_consent_required"})
        except Exception:
            return await self._respond(send, 503, {"error": "memory_management_unavailable"})

    @staticmethod
    def _route(path):
        if path == _PREFIX:
            return "list", None
        if path == _PREFIX + "/retention":
            return "retention", None
        if path == _PREFIX + "/retention/policy":
            return "retention_policy", None
        match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{1,128})/retention-pin", path)
        if match:
            return "retention_pin", match.group(1)
        if path == _PREFIX + "/retention/cleanup":
            return "retention_cleanup", None
        if path == _PREFIX + "/review":
            return "review", None
        if path == _PREFIX + "/review/history":
            return "review_history", None
        match = re.fullmatch(re.escape(_PREFIX) + r"/review/([A-Za-z0-9_-]{1,128})/([A-Za-z0-9_-]{1,128})/dismiss", path)
        if match:
            return "dismiss", (match.group(1), match.group(2))
        match = re.fullmatch(re.escape(_PREFIX) + r"/review/([A-Za-z0-9_-]{1,128})/([A-Za-z0-9_-]{1,128})/restore", path)
        if match:
            return "restore", (match.group(1), match.group(2))
        match = re.fullmatch(re.escape(_PREFIX) + r"/review/([A-Za-z0-9_-]{1,128})/([A-Za-z0-9_-]{1,128})", path)
        if match:
            return "inspect", (match.group(1), match.group(2))
        if path == _PREFIX + "/export":
            return "export", None
        if path == _PREFIX + "/consent":
            return "consent", None
        if path == _PREFIX + "/clear":
            return "clear", None
        match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{1,128})", path)
        if match:
            return "correct", match.group(1)
        match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{1,128})/confirm", path)
        if match:
            return "confirm", match.group(1)
        match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{1,128})/delete", path)
        if match:
            return "delete", match.group(1)
        return None, None

    async def _audit(self, owner_id, action, outcome, metadata):
        payload = {
            "owner_digest": self._digest(owner_id),
            "action": action,
            **metadata,
        }
        await asyncio.to_thread(
            self.audit.append,
            correlation_id=str(uuid.uuid4()),
            event_type="memory_management",
            outcome=outcome,
            payload=payload,
        )

    @staticmethod
    def _digest(value):
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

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
    async def _body(receive):
        body = bytearray()
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                raise ValueError("client_disconnected")
            if message.get("type") != "http.request":
                continue
            body.extend(message.get("body", b""))
            if len(body) > _MAX_BODY:
                raise ValueError("request_too_large")
            if not message.get("more_body", False):
                break
        try:
            value = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("invalid_json") from None
        if not isinstance(value, dict):
            raise ValueError("invalid_json")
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
