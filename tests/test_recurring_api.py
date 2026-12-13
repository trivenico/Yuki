import asyncio
import json
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from api.recurring import AuthenticatedRecurringAutomationAPI
from automation.recurrence import RecurrenceRule
from automation.recurring_job_store import RecurringJobStore
from core.auth import BuiltInAuthService


class _Downstream:
    async def __call__(self, scope, receive, send):
        body = b'{"delegated":true}'
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})


class AuthenticatedRecurringAutomationAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        self.auth.bootstrap_admin("owner-one", "a-secure-owner-password")
        self.one = self.auth.authenticate("owner-one", "a-secure-owner-password")
        self.auth.create_account("owner-two", "another-secure-password")
        self.two = self.auth.authenticate("owner-two", "another-secure-password")
        self.store = RecurringJobStore(root / "recurring.sqlite3")
        self.app = AuthenticatedRecurringAutomationAPI(_Downstream(), self.auth, self.store)

    def request(self, method, path, payload=None, token=None, query=b"", extra_headers=()):
        async def run():
            body = json.dumps(payload).encode() if payload is not None else b""
            consumed = False
            sent = []
            async def receive():
                nonlocal consumed
                if consumed:
                    return {"type": "http.disconnect"}
                consumed = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
            headers.extend(extra_headers)
            await self.app({"type": "http", "method": method, "path": path,
                            "headers": headers, "query_string": query}, receive, send)
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def payload(self):
        start = (datetime.now(timezone.utc) + timedelta(days=2)).date()
        return {
            "name": "Daily review",
            "rule": {"frequency": "daily", "start_date": start.isoformat(),
                     "local_time": "09:00:00", "timezone_name": "UTC"},
            "workflow_definition": [{"name": "review", "action": "emit",
                                     "argument": "Review status", "requires_approval": True}],
        }

    def create(self):
        return self.request("POST", "/v1/automation/recurring", self.payload(), self.one.token)

    def test_authentication_required_and_request_cannot_choose_owner(self):
        status, body = self.request("GET", "/v1/automation/recurring")
        self.assertEqual((status, body["error"]), (401, "authentication_required"))
        payload = self.payload()
        payload["owner_id"] = self.two.user.user_id
        status, body = self.request("POST", "/v1/automation/recurring", payload, self.one.token)
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

    def test_duplicate_authorization_headers_fail_closed(self):
        status, body = self.request(
            "GET", "/v1/automation/recurring", token=self.one.token,
            extra_headers=[(b"authorization", f"Bearer {self.two.token}".encode())],
        )
        self.assertEqual((status, body["error"]), (401, "authentication_required"))

    def test_owner_scoped_create_list_read_and_lifecycle(self):
        status, body = self.create()
        self.assertEqual(status, 201)
        job = body["job"]
        job_id = job["job_id"]
        self.assertEqual(job["owner_id"], self.one.user.user_id)
        status, body = self.request("GET", "/v1/automation/recurring", token=self.two.token)
        self.assertEqual(body["jobs"], [])
        status, body = self.request("GET", f"/v1/automation/recurring/{job_id}", token=self.two.token)
        self.assertEqual((status, body["error"]), (404, "not_found"))

        status, body = self.request("POST", f"/v1/automation/recurring/{job_id}/pause",
                                    {"expected_version": job["version"]}, self.two.token)
        self.assertEqual((status, body["error"]), (404, "not_found"))
        status, body = self.request("POST", f"/v1/automation/recurring/{job_id}/pause",
                                    {"expected_version": job["version"]}, self.one.token)
        self.assertEqual((status, body["job"]["enabled"]), (200, False))
        paused_version = body["job"]["version"]
        status, body = self.request("POST", f"/v1/automation/recurring/{job_id}/resume",
                                    {"expected_version": paused_version}, self.one.token)
        self.assertEqual((status, body["job"]["enabled"]), (200, True))
        status, body = self.request("POST", f"/v1/automation/recurring/{job_id}/cancel",
                                    {"expected_version": body["job"]["version"]}, self.one.token)
        self.assertEqual((status, body["job"]["enabled"]), (200, False))

    def test_stale_version_and_invalid_fields_are_rejected(self):
        status, body = self.create()
        job_id, version = body["job"]["job_id"], body["job"]["version"]
        status, body = self.request("POST", f"/v1/automation/recurring/{job_id}/pause",
                                    {"expected_version": version, "enabled": False}, self.one.token)
        self.assertEqual((status, body["error"]), (400, "invalid_request"))
        status, body = self.request("POST", f"/v1/automation/recurring/{job_id}/pause",
                                    {"expected_version": version}, self.one.token)
        self.assertEqual(status, 200)
        status, body = self.request("POST", f"/v1/automation/recurring/{job_id}/resume",
                                    {"expected_version": version}, self.one.token)
        self.assertEqual((status, body["error"]), (409, "version_conflict"))

    def test_audit_history_is_owner_scoped_and_records_lifecycle(self):
        status, body = self.create()
        self.assertEqual(status, 201)
        job = body["job"]
        job_id = job["job_id"]
        status, body = self.request(
            "GET", f"/v1/automation/recurring/{job_id}/audit", token=self.one.token
        )
        self.assertEqual(status, 200)
        self.assertEqual([event["event_type"] for event in body["events"]], ["created"])
        status, body = self.request(
            "GET", f"/v1/automation/recurring/{job_id}/audit", token=self.two.token
        )
        self.assertEqual((status, body["error"]), (404, "not_found"))
        status, body = self.request(
            "POST", f"/v1/automation/recurring/{job_id}/pause",
            {"expected_version": job["version"]}, self.one.token
        )
        self.assertEqual(status, 200)
        status, body = self.request(
            "POST", f"/v1/automation/recurring/{job_id}/resume",
            {"expected_version": body["job"]["version"]}, self.one.token
        )
        self.assertEqual(status, 200)
        status, body = self.request(
            "POST", f"/v1/automation/recurring/{job_id}/cancel",
            {"expected_version": body["job"]["version"]}, self.one.token
        )
        self.assertEqual(status, 200)
        status, body = self.request(
            "GET", f"/v1/automation/recurring/{job_id}/audit", token=self.one.token
        )
        self.assertEqual(
            [event["event_type"] for event in reversed(body["events"])],
            ["created", "paused", "resumed", "cancelled"],
        )
        self.assertTrue(self.store.verify_audit_chain())
        self.assertNotIn(self.one.user.user_id, json.dumps(body["events"]))

    def test_audit_chain_detects_database_tampering(self):
        self.create()
        with self.store._connect() as db:
            db.execute("UPDATE recurring_audit_events SET event_type='cancelled' WHERE event_id=1")
        self.assertFalse(self.store.verify_audit_chain())

    def test_unknown_route_delegated(self):
        status, body = self.request("GET", "/healthz")
        self.assertEqual((status, body["delegated"]), (200, True))


if __name__ == "__main__":
    unittest.main()
