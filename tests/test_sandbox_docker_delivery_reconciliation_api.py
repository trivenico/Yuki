"""Authenticated Docker delivery reconciliation API tests; authored, not run."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.sandbox_docker_delivery_reconciliation import (
    AuthenticatedDockerDeliveryReconciliationAPI,
)
from core.sandbox_docker_delivery_receipts import SQLiteDockerEvidenceDeliveryReceipts


class _Auth:
    def __init__(self, permissions):
        self.user = SimpleNamespace(user_id="operator-1", permissions=frozenset(permissions))

    def resolve_session(self, token):
        return self.user if token == "valid-session-token-123456" else None


class DockerDeliveryReconciliationAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "delivery.db")
        self.receipts = SQLiteDockerEvidenceDeliveryReceipts(self.path)
        self.cert = "a" * 64
        self.delivery = "delivery-identifier-0001"
        self.digest = "b" * 64
        self.receipts.begin(
            certificate_sha256=self.cert, delivery_id=self.delivery,
            envelope_sha256=self.digest,
        )
        self.app = AuthenticatedDockerDeliveryReconciliationAPI(
            self._fallback, _Auth({"agents:read", "agents:manage"}),
            database_path=self.path,
        )

    async def _fallback(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    def _request(self, method, path, payload=None, token="valid-session-token-123456"):
        async def run():
            sent = []
            body = json.dumps(payload).encode() if payload is not None else b""
            consumed = False
            async def receive():
                nonlocal consumed
                if consumed:
                    return {"type": "http.request", "body": b"", "more_body": False}
                consumed = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            headers = [(b"authorization", ("Bearer " + token).encode())] if token else []
            await self.app(
                {"type": "http", "method": method, "path": path,
                 "query_string": b"", "headers": headers},
                receive, send,
            )
            status = sent[0]["status"]
            response = json.loads(sent[1]["body"] or b"{}")
            return status, response
        return asyncio.run(run())

    def test_read_and_review_routes_are_authenticated(self):
        status, body = self._request("GET", "/v1/sandbox/docker-delivery-reconciliation")
        self.assertEqual(status, 200)
        self.assertEqual(body["unresolved"][0]["status"], "started")
        status, body = self._request(
            "POST", "/v1/sandbox/docker-delivery-reconciliation/decision",
            {"certificate_sha256": self.cert, "delivery_id": self.delivery,
             "decision": "keep_unresolved",
             "reason": "The verifier outcome is ambiguous and requires investigation."},
        )
        self.assertEqual(status, 201)
        self.assertGreater(body["review_event_id"], 0)

    def test_missing_session_is_rejected(self):
        status, body = self._request(
            "GET", "/v1/sandbox/docker-delivery-reconciliation", token=None,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "authentication_required")

    def test_read_only_role_cannot_record_operator_decision(self):
        self.app = AuthenticatedDockerDeliveryReconciliationAPI(
            self._fallback, _Auth({"agents:read"}), database_path=self.path,
        )
        status, body = self._request(
            "POST", "/v1/sandbox/docker-delivery-reconciliation/decision",
            {"certificate_sha256": self.cert, "delivery_id": self.delivery,
             "decision": "keep_unresolved",
             "reason": "The verifier outcome is ambiguous and requires investigation."},
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "forbidden")

    def test_duplicate_json_keys_are_rejected(self):
        async def run():
            sent = []
            raw = (b'{"certificate_sha256":"' + self.cert.encode()
                   + b'","delivery_id":"' + self.delivery.encode()
                   + b'","decision":"keep_unresolved","decision":"retire_delivery_id",'
                   b'"reason":"This duplicate key payload must be rejected."}')
            used = False
            async def receive():
                nonlocal used
                if used:
                    return {"type": "http.request", "body": b"", "more_body": False}
                used = True
                return {"type": "http.request", "body": raw, "more_body": False}
            async def send(message):
                sent.append(message)
            await self.app(
                {"type": "http", "method": "POST",
                 "path": "/v1/sandbox/docker-delivery-reconciliation/decision",
                 "query_string": b"", "headers":[
                     (b"authorization", b"Bearer valid-session-token-123456")
                 ]}, receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        status, body = asyncio.run(run())
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_json")
