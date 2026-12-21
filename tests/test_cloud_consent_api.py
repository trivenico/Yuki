from __future__ import annotations

import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from api.cloud_consent import AuthenticatedCloudConsentAPI
from core.authorization import Principal
from core.cloud_consent_approval import SQLiteOwnerApprovalReferenceStore
from core.cloud_consent_store import CloudConsentGrantService, SQLiteCloudConsentStore
from core.production_security import ProductionSecurityContext


class _Auth:
    def resolve_session(self, token):
        return SimpleNamespace(user_id=("owner-2" if token == "session-owner-2" else "owner-1")) if token in {"session-valid", "session-owner-2"} else None


def _security_context():
    # The API needs only the trusted actor resolver; avoid constructing an
    # independent audit anchor in this focused HTTP contract test.
    security = object.__new__(ProductionSecurityContext)
    object.__setattr__(
        security, "principal_for_actor",
        lambda actor_id: Principal(actor_id, "human"),
    )
    object.__setattr__(security, "verify_audit_integrity", lambda: None)
    decisions = []
    object.__setattr__(security, "authorization_gateway", SimpleNamespace(
        require=lambda request: decisions.append(request),
    ))
    object.__setattr__(security, "policy_revision", "policy-test")
    object.__setattr__(security, "approval_requests", decisions)
    return security


async def _request(app, path, payload=None, token="session-valid", method="POST", extra_headers=()):
    body = payload if isinstance(payload, bytes) else json.dumps(payload or {}).encode("utf-8")
    sent = False
    messages = []

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    headers = []
    if token is not None:
        headers.append((b"authorization", ("Bearer " + token).encode("ascii")))
    headers.extend(extra_headers)
    await app({
        "type": "http", "method": method, "path": path,
        "headers": headers,
    }, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    response_body = next(item["body"] for item in messages if item["type"] == "http.response.body")
    return status, json.loads(response_body)


class AuthenticatedCloudConsentAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteCloudConsentStore(Path(self.temp.name) / "consent.sqlite3")
        self.approvals = SQLiteOwnerApprovalReferenceStore(
            Path(self.temp.name) / "approvals.sqlite3",
        )
        self.audit_events = []
        self.grants = CloudConsentGrantService(
            self.store,
            verify_owner_approval=lambda **kwargs: (
                kwargs["approval_reference"] == "approval-ref-1"
            ),
            audit=lambda event: self.audit_events.append(event),
        )
        self.security = _security_context()
        self.app = AuthenticatedCloudConsentAPI(
            lambda scope, receive, send: None,
            _Auth(),
            self.grants,
            self.security,
            self.approvals,
        )

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_owner_approval_endpoint_issues_exact_request_bound_reference(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "ttl_seconds": 120,
        }
        status, result = await _request(
            self.app, "/v1/cloud-consent/approvals", payload,
        )
        self.assertEqual(status, 201)
        reference = result["approval_reference"]
        self.assertEqual(result["expires_in_seconds"], 120)
        self.assertEqual(len(self.security.approval_requests), 1)
        request = self.security.approval_requests[0]
        self.assertEqual(request.action, "provider:cloud_consent:approve")
        self.assertEqual(request.principal, Principal("owner-1", "human"))
        self.assertEqual(request.task_id, payload["task_id"])
        self.assertEqual(request.expected_policy_revision, "policy-test")

        self.grants._verify = self.approvals.consume
        grant_payload = {
            key: payload[key] for key in (
                "task_id", "classification", "prompt_digest", "destination_digest",
            )
        }
        grant_payload["approval_reference"] = reference
        status, grant_result = await _request(
            self.app, "/v1/cloud-consent/grants", grant_payload,
        )
        self.assertEqual(status, 201)
        self.assertIsInstance(grant_result["grant"], str)
        self.assertFalse(self.approvals.consume(
            principal=Principal("owner-1", "human"),
            approval_reference=reference,
            task_id=payload["task_id"],
            classification=payload["classification"],
            prompt_digest=payload["prompt_digest"],
            destination_digest=payload["destination_digest"],
        ))

    async def test_approval_endpoint_fails_closed_when_gateway_denies(self):
        self.security.authorization_gateway.require = lambda request: (
            (_ for _ in ()).throw(PermissionError("approval_policy_denied"))
        )
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
        }
        status, result = await _request(
            self.app, "/v1/cloud-consent/approvals", payload,
        )
        self.assertEqual(status, 403)
        self.assertEqual(result["error"], "cloud_consent_denied")
        self.assertFalse(self.approvals.consume(
            principal=Principal("owner-1", "human"),
            approval_reference="nonexistent",
            task_id=payload["task_id"],
            classification=payload["classification"],
            prompt_digest=payload["prompt_digest"],
            destination_digest=payload["destination_digest"],
        ))

    async def test_approval_endpoint_rejects_non_public_and_missing_store(self):
        payload = {
            "task_id": "sensitive-task",
            "classification": "confidential",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
        }
        status, result = await _request(
            self.app, "/v1/cloud-consent/approvals", payload,
        )
        self.assertEqual(status, 403)
        self.assertEqual(result["error"], "public_data_only")
        self.assertEqual(self.security.approval_requests, [])

    async def test_issue_and_revoke_are_authenticated_and_audited(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "approval-ref-1",
            "ttl_seconds": 120,
        }
        status, result = await _request(self.app, "/v1/cloud-consent/grants", payload)
        self.assertEqual(status, 201)
        self.assertEqual(result["expires_in_seconds"], 120)
        self.assertIsInstance(result["grant"], str)
        self.assertEqual(
            [event["event"] for event in self.audit_events],
            ["cloud_consent_grant_issue_requested", "cloud_consent_grant_issued"],
        )

        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", {"grant": result["grant"]}
        )
        self.assertEqual(status, 200)
        self.assertEqual(result, {"revoked": True})
        self.assertEqual(self.audit_events[-2]["event"], "cloud_consent_grant_revoke_requested")
        self.assertEqual(self.audit_events[-1]["event"], "cloud_consent_grant_revoked")

    async def test_stale_or_unavailable_audit_anchor_blocks_grant(self):
        object.__setattr__(
            self.app.security, "verify_audit_integrity",
            lambda: (_ for _ in ()).throw(RuntimeError("audit_anchor_unavailable")),
        )
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "approval-ref-1",
        }
        status, result = await _request(self.app, "/v1/cloud-consent/grants", payload)
        self.assertEqual(status, 503)
        self.assertEqual(result["error"], "cloud_consent_unavailable")
        self.assertEqual(self.audit_events, [])

    async def test_stale_or_unavailable_audit_anchor_blocks_revoke(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "approval-ref-1",
        }
        status, result = await _request(self.app, "/v1/cloud-consent/grants", payload)
        self.assertEqual(status, 201)
        grant = result["grant"]
        event_count = len(self.audit_events)
        object.__setattr__(
            self.app.security, "verify_audit_integrity",
            lambda: (_ for _ in ()).throw(RuntimeError("audit_anchor_unavailable")),
        )
        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", {"grant": grant},
        )
        self.assertEqual(status, 503)
        self.assertEqual(result["error"], "cloud_consent_unavailable")
        self.assertEqual(len(self.audit_events), event_count)
        # Restoring the trusted check allows the owner to revoke the still-live grant.
        object.__setattr__(self.app.security, "verify_audit_integrity", lambda: None)
        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", {"grant": grant},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result, {"revoked": True})

    async def test_oversized_body_returns_413_without_issuing_grant(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "approval-ref-1",
            "padding": "x" * 9000,
        }
        status, result = await _request(self.app, "/v1/cloud-consent/grants", payload)
        self.assertEqual(status, 413)
        self.assertEqual(result["error"], "request_body_too_large")
        self.assertEqual(self.audit_events, [])


    async def test_duplicate_json_keys_are_rejected_before_grant_issue(self):
        body = (
            b'{"task_id":"first","task_id":"second",'
            b'"classification":"public","prompt_digest":"' + b'a' * 64
            + b'","destination_digest":"' + b'b' * 64
            + b'","approval_reference":"approval-ref-1"}'
        )
        status, result = await _request(self.app, "/v1/cloud-consent/grants", body)
        self.assertEqual(status, 400)
        self.assertEqual(result["error"], "invalid_request")
        self.assertEqual(self.audit_events, [])

    async def test_non_standard_json_constants_are_rejected(self):
        body = b'{"grant":"token","unexpected":NaN}'
        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", body,
        )
        self.assertEqual(status, 400)
        self.assertEqual(result["error"], "invalid_request")
        self.assertEqual(self.audit_events, [])


    async def test_duplicate_authorization_headers_are_rejected(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "approval-ref-1",
        }
        status, result = await _request(
            self.app,
            "/v1/cloud-consent/grants",
            payload,
            extra_headers=((b"authorization", b"Bearer session-owner-2"),),
        )
        self.assertEqual(status, 401)
        self.assertEqual(result["error"], "authentication_required")
        self.assertEqual(self.audit_events, [])

    async def test_bearer_token_with_embedded_whitespace_is_rejected(self):
        status, result = await _request(
            self.app,
            "/v1/cloud-consent/grants",
            {},
            token="session-valid extra",
        )
        self.assertEqual(status, 401)
        self.assertEqual(result["error"], "authentication_required")
        self.assertEqual(self.audit_events, [])

    async def test_missing_session_is_rejected(self):
        status, result = await _request(
            self.app, "/v1/cloud-consent/grants", {}, token=None
        )
        self.assertEqual(status, 401)
        self.assertEqual(result["error"], "authentication_required")

    async def test_grant_cannot_be_revoked_by_another_owner(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "approval-ref-1",
        }
        status, result = await _request(self.app, "/v1/cloud-consent/grants", payload)
        self.assertEqual(status, 201)
        grant = result["grant"]

        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", {"grant": grant},
            token="session-owner-2",
        )
        self.assertEqual(status, 409)
        self.assertEqual(result["error"], "grant_revoke_not_confirmed")

        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", {"grant": grant},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result, {"revoked": True})

    async def test_completion_audit_failure_reports_grant_already_revoked(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "approval-ref-1",
        }
        status, result = await _request(self.app, "/v1/cloud-consent/grants", payload)
        self.assertEqual(status, 201)
        grant = result["grant"]

        def fail_completion_audit(event):
            if event["event"] == "cloud_consent_grant_revoked":
                raise RuntimeError("audit backend unavailable")

        self.grants._audit = fail_completion_audit
        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", {"grant": grant},
        )
        self.assertEqual(status, 503)
        self.assertEqual(result, {
            "error": "grant_revoked_audit_pending", "revoked": True,
        })

        # A retry cannot accidentally imply the grant is still active.
        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", {"grant": grant},
        )
        self.assertEqual(status, 409)
        self.assertEqual(result["error"], "grant_revoke_not_confirmed")

    async def test_completion_audit_false_reports_grant_already_revoked(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "approval-ref-1",
        }
        status, result = await _request(self.app, "/v1/cloud-consent/grants", payload)
        self.assertEqual(status, 201)
        grant = result["grant"]

        def reject_completion_audit(event):
            self.audit_events.append(event)
            return event["event"] != "cloud_consent_grant_revoked"

        self.grants._audit = reject_completion_audit
        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", {"grant": grant},
        )
        self.assertEqual(status, 503)
        self.assertEqual(result, {
            "error": "grant_revoked_audit_pending", "revoked": True,
        })

        # The store transition committed despite the audit callback's False.
        status, result = await _request(
            self.app, "/v1/cloud-consent/grants/revoke", {"grant": grant},
        )
        self.assertEqual(status, 409)
        self.assertEqual(result["error"], "grant_revoke_not_confirmed")

    async def test_invalid_owner_approval_is_rejected(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "not-approved",
        }
        status, result = await _request(self.app, "/v1/cloud-consent/grants", payload)
        self.assertEqual(status, 403)
        self.assertEqual(result["error"], "cloud_consent_denied")

    async def test_caller_boolean_is_not_accepted_as_consent(self):
        payload = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": "a" * 64,
            "destination_digest": "b" * 64,
            "approval_reference": "approval-ref-1",
            "cloud_consent": True,
        }
        status, result = await _request(self.app, "/v1/cloud-consent/grants", payload)
        self.assertEqual(status, 400)
        self.assertEqual(result["error"], "invalid_request")

    async def test_non_post_method_is_rejected(self):
        status, result = await _request(
            self.app, "/v1/cloud-consent/grants", {}, method="GET"
        )
        self.assertEqual(status, 405)
        self.assertEqual(result["error"], "method_not_allowed")


if __name__ == "__main__":
    unittest.main()
