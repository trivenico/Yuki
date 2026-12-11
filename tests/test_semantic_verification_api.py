from __future__ import annotations

import asyncio
from types import SimpleNamespace

from api.conversations import YukiConversationAPI
from core.semantic_verification_audit import SemanticVerificationAuditStore


class _Auth:
    def __init__(self, user=None):
        self.user = user

    def resolve_session(self, token):
        return self.user if token == "valid-session" else None


def _request(api, *, token="valid-session", query=b""):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    headers = [(b"authorization", b"Bearer " + token.encode("ascii"))] if token else []
    scope = {
        "type": "http", "method": "GET",
        "path": "/v1/diagnostics/semantic-verification",
        "query_string": query, "headers": headers,
    }
    asyncio.run(api(scope, receive, send))
    import json
    body = next(item["body"] for item in sent if item["type"] == "http.response.body")
    status = next(item["status"] for item in sent if item["type"] == "http.response.start")
    return status, json.loads(body)


def _api(store, user_id="owner-a"):
    # Exercise the ASGI endpoint with a deliberately minimal auth double;
    # constructor validation for the full production composition is covered
    # by the application runtime's existing contract.
    api = YukiConversationAPI.__new__(YukiConversationAPI)
    api.auth = _Auth(SimpleNamespace(user_id=user_id))
    api.semantic_verification_audit = store
    return api


def _record(store, owner):
    store.record(
        owner_id=owner, conversation_id=f"conversation-{owner}",
        answer="private answer", evidence=[{
            "source": "private-source", "source_record_id": "secret-record",
            "claim_key": "private-claim",
        }],
        verifier_identity=("provider", "private-model", "https://private.invalid"),
        report={
            "valid": True, "claim_count": 1, "supported_count": 1,
            "unsupported_claims": [], "uncertain_claims": [],
        },
        reason_code="all_claims_supported",
    )


def test_authenticated_audit_endpoint_returns_only_callers_records(tmp_path):
    store = SemanticVerificationAuditStore(tmp_path / "audit.sqlite3")
    _record(store, "owner-a")
    _record(store, "owner-b")

    status, payload = _request(_api(store, "owner-a"))

    assert status == 200
    assert len(payload["records"]) == 1
    record = payload["records"][0]
    assert record["conversation_id"] == "conversation-owner-a"
    assert record["outcome"] == "valid"
    serialized = str(payload)
    assert "owner-b" not in serialized
    assert "answer_sha256" not in serialized
    assert "evidence_refs" not in serialized
    assert "private-model" not in serialized
    assert "secret-record" not in serialized


def test_audit_endpoint_requires_authenticated_session(tmp_path):
    store = SemanticVerificationAuditStore(tmp_path / "audit.sqlite3")
    api = _api(store)
    status, payload = _request(api, token="invalid-session")

    assert status == 401
    assert payload == {"error": "authentication_required"}


def test_audit_endpoint_bounds_limit_and_rejects_unknown_query_parameters(tmp_path):
    store = SemanticVerificationAuditStore(tmp_path / "audit.sqlite3")
    api = _api(store)

    assert _request(api, query=b"limit=101")[0] == 400
    assert _request(api, query=b"owner_id=owner-b")[0] == 400
    assert _request(api, query=b"limit=not-a-number")[0] == 400
