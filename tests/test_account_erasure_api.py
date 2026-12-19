import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.account_erasure import AuthenticatedAccountErasureAPI
from core.account_erasure_ledger import AccountErasureLedger
from core.auth import BuiltInAuthService


class AccountErasureAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"))
        self.auth.bootstrap_admin("owner-a", "CorrectHorseBatteryStaple!2026")
        issued = self.auth.authenticate("owner-a", "CorrectHorseBatteryStaple!2026")
        self.token_a = issued.token
        self.owner_id = issued.user.user_id
        self.ledger = AccountErasureLedger(root / "erasure.sqlite3")
        self.delegated = []
        async def app(scope, receive, send):
            self.delegated.append(scope.get("path"))
            await self._send(send, 200, {"delegated": True})
        self.api = AuthenticatedAccountErasureAPI(app, self.auth, self.ledger)

    def tearDown(self):
        self.temp.cleanup()

    async def _send(self, send, status, payload):
        body = json.dumps(payload).encode()
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": body})

    def _call(self, path, *, method="GET", token=None, body=b"", extra_headers=None):
        messages = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []
        async def receive():
            return messages.pop(0)
        async def send(message):
            sent.append(message)
        scope = {
            "type": "http", "method": method, "path": path,
            "headers": (
                ([(b"authorization", ("Bearer " + token).encode())] if token else [])
                + list(extra_headers or [])
            ),
        }
        asyncio.run(self.api(scope, receive, send))
        status = next(item["status"] for item in sent if item["type"] == "http.response.start")
        response_body = b"".join(item.get("body", b"") for item in sent if item["type"] == "http.response.body")
        return status, json.loads(response_body or b"{}")

    def test_status_requires_authentication_and_does_not_leak_other_owner_requests(self):
        self.assertEqual(self._call("/v1/account/erasure/status")[0], 401)
        self.ledger.create_request(
            owner_id="owner-b", idempotency_key="delete-b",
            actor_id="owner-b", policy_version="privacy-v1",
        )
        status, payload = self._call("/v1/account/erasure/status", token=self.token_a)
        self.assertEqual(status, 200)
        self.assertFalse(payload["erasure_requested"])
        self.assertEqual(payload["requests"], [])
        self.assertEqual(payload["account_access"], "active")

    def test_request_requires_explicit_confirmation_and_is_idempotent(self):
        self.assertEqual(self._call(
            "/v1/account/erasure", method="POST", token=self.token_a,
            body=b'{"confirm":false,"idempotency_key":"delete-a","recovery_token":"0123456789abcdef0123456789abcdef"}',
        )[0], 400)
        body = b'{"confirm":true,"idempotency_key":"delete-a","recovery_token":"0123456789abcdef0123456789abcdef"}'
        status, response = self._call("/v1/account/erasure", method="POST", token=self.token_a, body=body)
        self.assertEqual(status, 202)
        self.assertFalse(response["deletion_complete"])
        self.assertEqual(response["request"]["status"], "in_progress")
        stage = self.ledger.get_stage(
            owner_id=self.owner_id, request_id=response["request"]["request_id"],
            stage_name="session_revocation",
        )
        self.assertEqual(stage["status"], "completed")
        self.assertIsNone(self.auth.resolve_session(self.token_a))
        recovery_token = "0123456789abcdef0123456789abcdef"
        status, recovered = self._call(
            "/v1/account/erasure/status",
            extra_headers=[(b"x-yuki-erasure-recovery", recovery_token.encode("ascii"))],
        )
        self.assertEqual(status, 200)
        self.assertTrue(recovered["erasure_requested"])
        self.assertEqual(recovered["requests"][0]["request_id"], response["request"]["request_id"])
        self.assertNotIn("recovery_token_hash", str(recovered))
        self.assertEqual(self._call(
            "/v1/account/erasure/status",
            extra_headers=[(b"x-yuki-erasure-recovery", b"wrong-recovery-token-012345678901234567890")],
        )[0], 401)
        with self.assertRaises(Exception):
            self.auth.authenticate("owner-a", "CorrectHorseBatteryStaple!2026")

    def test_unverified_session_revocation_receipt_cannot_complete_stage(self):
        self.auth.disable_and_revoke_sessions_for_erasure = lambda owner_id, request_id: {
            "owner_found": True, "verified": True,
            "remaining_unrevoked_sessions": 0,
            "evidence_ref": "auth-session-revocation:forged",
            # Missing disabled=True must fail closed even if other fields look valid.
        }
        body = b'{"confirm":true,"idempotency_key":"delete-unverified","recovery_token":"0123456789abcdef0123456789abcdef"}'
        status, _ = self._call(
            "/v1/account/erasure", method="POST", token=self.token_a, body=body,
        )
        self.assertEqual(status, 503)
        request = self.ledger.list_owner_requests(owner_id=self.owner_id, limit=1)[0]
        stage = self.ledger.get_stage(
            owner_id=self.owner_id, request_id=request["request_id"],
            stage_name="session_revocation",
        )
        self.assertEqual(stage["status"], "failed")
        self.assertEqual(stage["reason_code"], "session_revocation_unverified")
        self.assertIsNotNone(self.auth.resolve_session(self.token_a))

    def test_malformed_session_revocation_receipt_releases_stage_lease(self):
        self.auth.disable_and_revoke_sessions_for_erasure = lambda owner_id, request_id: None
        body = b'{"confirm":true,"idempotency_key":"delete-malformed","recovery_token":"0123456789abcdef0123456789abcdef"}'
        status, _ = self._call(
            "/v1/account/erasure", method="POST", token=self.token_a, body=body,
        )
        self.assertEqual(status, 503)
        request = self.ledger.list_owner_requests(owner_id=self.owner_id, limit=1)[0]
        stage = self.ledger.get_stage(
            owner_id=self.owner_id, request_id=request["request_id"],
            stage_name="session_revocation",
        )
        self.assertEqual(stage["status"], "failed")
        self.assertEqual(stage["reason_code"], "session_revocation_unverified")

    def test_session_revocation_adapter_error_releases_stage_lease(self):
        def fail_revocation(owner_id, request_id):
            raise RuntimeError("simulated auth storage failure")
        self.auth.disable_and_revoke_sessions_for_erasure = fail_revocation
        body = b'{"confirm":true,"idempotency_key":"delete-a","recovery_token":"0123456789abcdef0123456789abcdef"}'
        status, payload = self._call(
            "/v1/account/erasure", method="POST", token=self.token_a, body=body,
        )
        self.assertEqual(status, 503)
        request = self.ledger.list_owner_requests(owner_id=self.owner_id, limit=1)[0]
        stage = self.ledger.get_stage(
            owner_id=self.owner_id, request_id=request["request_id"],
            stage_name="session_revocation",
        )
        self.assertEqual(stage["status"], "failed")
        self.assertEqual(stage["reason_code"], "session_revocation_adapter_error")
        # Public stage summaries intentionally omit worker lease credentials.
        self.assertNotIn("lease_owner", stage)
        self.assertNotIn("lease_token", stage)

    def test_owner_identity_cannot_be_spoofed_in_request_body(self):
        status, _ = self._call(
            "/v1/account/erasure", method="POST", token=self.token_a,
            body=b'{"confirm":true,"idempotency_key":"delete-a","recovery_token":"0123456789abcdef0123456789abcdef","owner_id":"owner-b"}',
        )
        self.assertEqual(status, 400)
        self.assertFalse(self.ledger.is_owner_erasure_tombstoned(owner_id="owner-b"))

    def test_duplicate_json_keys_are_rejected(self):
        status, _ = self._call(
            "/v1/account/erasure", method="POST", token=self.token_a,
            body=b'{"confirm":true,"confirm":true,"idempotency_key":"delete-a","recovery_token":"0123456789abcdef0123456789abcdef"}',
        )
        self.assertEqual(status, 400)
        self.assertFalse(self.ledger.is_owner_erasure_tombstoned(owner_id=self.owner_id))

    def test_unrelated_paths_delegate_to_existing_application(self):
        status, payload = self._call("/v1/chat", token=self.token_a)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"delegated": True})
        self.assertEqual(self.delegated, ["/v1/chat"])


if __name__ == "__main__":
    unittest.main()
