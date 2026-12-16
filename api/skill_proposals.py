"""Session-authenticated HTTP API for owner-scoped skill proposals."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs

from core.authorized_skill_proposals import (
    AuthorizedSkillProposalService, SkillProposalAuthorizationError,
)
from core.skill_improvement_proposals import SkillProposalError

_PREFIX = "/v1/skill-proposals"
_MAX_BODY = 16 * 1024
_PROPOSAL_ID = re.compile(r"^[0-9a-f]{32}$")
_OWNER_ID = re.compile(r"^[A-Za-z0-9_.@+-]{1,128}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("non_finite_json_constant")


class AuthenticatedSkillProposalAPI:
    """Expose proposal metadata only; never expose raw stores or candidate code."""

    def __init__(self, app, service: AuthorizedSkillProposalService):
        if not isinstance(service, AuthorizedSkillProposalService):
            raise TypeError("service must be an AuthorizedSkillProposalService")
        self.app = app
        self.service = service

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if path != _PREFIX and not path.startswith(_PREFIX + "/"):
            return await self.app(scope, receive, send)
        token = self._bearer(scope)
        if token is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        user = await asyncio.to_thread(self.service.auth.resolve_session, token)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        method = scope.get("method", "GET").upper()
        try:
            if path == _PREFIX:
                if method == "POST":
                    body = await self._body(receive)
                    required = {
                        "skill_name", "base_manifest_sha256",
                        "proposed_artifact_sha256", "version", "rationale", "evidence",
                    }
                    if set(body) != required:
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    proposal = await asyncio.to_thread(self.service.submit, token, **body)
                    return await self._respond(send, 201, {"proposal": proposal})
                if method == "GET":
                    query = self._query(scope)
                    if set(query) - {"limit"} or any(len(v) != 1 for v in query.values()):
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    raw_limit = query.get("limit", ["50"])[0]
                    if not re.fullmatch(r"[0-9]{1,3}", raw_limit):
                        return await self._respond(send, 400, {"error": "invalid_limit"})
                    proposals = await asyncio.to_thread(
                        self.service.list_mine, token, limit=int(raw_limit),
                    )
                    return await self._respond(send, 200, {"proposals": list(proposals)})
                return await self._respond(send, 405, {"error": "method_not_allowed"})

            own_match = re.fullmatch(re.escape(_PREFIX) + r"/([0-9a-f]{32})(/events)?", path)
            if own_match:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                proposal_id, events_suffix = own_match.groups()
                if events_suffix:
                    events = await asyncio.to_thread(
                        self.service.events_mine, token, proposal_id=proposal_id,
                    )
                    return await self._respond(send, 200, {"events": list(events)})
                proposal = await asyncio.to_thread(
                    self.service.get_mine, token, proposal_id=proposal_id,
                )
                if proposal is None:
                    return await self._respond(send, 404, {"error": "proposal_not_found"})
                return await self._respond(send, 200, {"proposal": proposal})

            action_match = re.fullmatch(
                re.escape(_PREFIX) + r"/owners/([A-Za-z0-9_.@+-]{1,128})/([0-9a-f]{32})/(review|rollback)",
                path,
            )
            if action_match:
                owner_id, proposal_id, action = action_match.groups()
                if method != "POST":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                body = await self._body(receive)
                if action == "rollback":
                    # Proposal-ledger rollback is not deployment rollback.
                    # Until registry revocation is composed atomically, refuse
                    # this route rather than imply that an active skill is disabled.
                    return await self._respond(send, 409, {
                        "error": "trusted_registry_rollback_not_configured",
                    })
                if action == "review":
                    if set(body) != {"decision", "review_evidence_sha256"}:
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    if not isinstance(body["review_evidence_sha256"], str) or not _SHA256.fullmatch(body["review_evidence_sha256"]):
                        return await self._respond(send, 400, {"error": "invalid_review_evidence"})
                    result = await asyncio.to_thread(
                        self.service.review, token, owner_id=owner_id,
                        proposal_id=proposal_id, decision=body["decision"],
                        review_evidence_sha256=body["review_evidence_sha256"],
                    )
                else:
                    if set(body) != {"rollback_evidence_sha256"}:
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    if not isinstance(body["rollback_evidence_sha256"], str) or not _SHA256.fullmatch(body["rollback_evidence_sha256"]):
                        return await self._respond(send, 400, {"error": "invalid_rollback_evidence"})
                    result = await asyncio.to_thread(
                        self.service.rollback, token, owner_id=owner_id,
                        proposal_id=proposal_id,
                        rollback_evidence_sha256=body["rollback_evidence_sha256"],
                    )
                return await self._respond(send, 200, {"proposal": result})

            return await self._respond(send, 404, {"error": "not_found"})
        except (SkillProposalAuthorizationError, PermissionError):
            return await self._respond(send, 403, {"error": "forbidden"})
        except KeyError:
            return await self._respond(send, 404, {"error": "proposal_not_found"})
        except SkillProposalError:
            return await self._respond(send, 400, {"error": "invalid_proposal_operation"})
        except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "skill_proposal_service_error"})

    @staticmethod
    def _bearer(scope):
        values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        if len(values) != 1:
            return None
        try:
            raw = values[0].decode("ascii")
        except UnicodeError:
            return None
        scheme, separator, token = raw.partition(" ")
        if (not separator or scheme.lower() != "bearer" or not token
                or len(token) > 256 or any(ch.isspace() for ch in token)):
            return None
        return token

    @staticmethod
    def _query(scope):
        raw = scope.get("query_string", b"")
        if not isinstance(raw, bytes) or len(raw) > 1024:
            raise ValueError("query_too_large")
        return parse_qs(
            raw.decode("ascii", "strict"), max_num_fields=2,
            keep_blank_values=True, strict_parsing=True,
        )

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
                raise ValueError("invalid_request_chunk")
            count += 1
            size += len(chunk)
            if count > 32 or size > _MAX_BODY:
                raise ValueError("request_body_too_large")
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        value = json.loads(
            b"".join(chunks).decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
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
            (b"x-content-type-options", b"nosniff"),
            (b"content-length", str(len(body)).encode("ascii")),
        ]})
        await send({"type": "http.response.body", "body": body})
