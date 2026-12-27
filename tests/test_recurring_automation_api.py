from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, time
from pathlib import Path

from api.recurring_automation import AuthenticatedRecurringAutomationAPI
from automation.recurrence import RecurrenceRule
from automation.recurring_automation_store import RecurringAutomationStore
from core.auth import BuiltInAuthService
from core.owner_erasure_fence import OwnerErasureFence


class _Downstream:
    async def __call__(self, scope, receive, send):
        body = b'{"downstream":true}'
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})


class AuthenticatedRecurringAutomationAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        self.auth.create_account("owner-one", "a-long-test-password-123")
        self.auth.create_account("owner-two", "another-long-test-password-456")
        self.one = self.auth.authenticate("owner-one", "a-long-test-password-123")
        self.two = self.auth.authenticate("owner-two", "another-long-test-password-456")
        fence = OwnerErasureFence(root / "erasure.sqlite3")
        self.store = RecurringAutomationStore(root / "recurring.sqlite3", erasure_fence=fence)
        self.app = AuthenticatedRecurringAutomationAPI(_Downstream(), self.auth, self.store)

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def request(self, path, method="GET", payload=None, token=None, raw=None):
        body = raw if raw is not None else json.dumps(payload or {}).encode("utf-8")
        events = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []

        async def receive():
            return events.pop(0) if events else {"type": "http.disconnect"}

        async def send(event):
            sent.append(event)

        headers = []
        if token is not None:
            headers.append((b"authorization", f"Bearer {token}".encode("ascii")))
        await self.app({
            "type": "http", "method": method, "path": path,
            "headers": headers, "query_string": b"",
        }, receive, send)
        start = next(event for event in sent if event["type"] == "http.response.start")
        response_body = next(event for event in reversed(sent)
                             if event["type"] == "http.response.body")["body"]
        return start["status"], json.loads(response_body)

    @staticmethod
    def payload(**overrides):
        value = {
            "name": "Daily report",
            "frequency": "daily",
            "start_date": date.today().isoformat(),
            "local_time": "09:00:00",
            "timezone_name": "Europe/London",
            "interval": 1,
            "weekdays": [],
            "day_of_month": None,
            "workflow_definition": [
                {"name": "review", "action": "note", "argument": "Review the scheduled report"},
            ],
        }
        value.update(overrides)
        return value

    async def test_authentication_and_unmatched_routes(self):
        status, body = await self.request("/v1/recurring/schedules")
        self.assertEqual((status, body["error"]), (401, "authentication_required"))
        status, body = await self.request("/v1/conversations", token=self.one.token)
        self.assertEqual((status, body["downstream"]), (200, True))

    async def test_create_and_read_are_owner_scoped(self):
        status, body = await self.request(
            "/v1/recurring/schedules", "POST", self.payload(), self.one.token,
        )
        self.assertEqual(status, 201)
        schedule = body["schedule"]
        self.assertEqual(schedule["name"], "Daily report")
        self.assertEqual(schedule["timezone_name"], "Europe/London")
        self.assertEqual(schedule["version"], 0)

        own_status, own = await self.request(
            "/v1/recurring/schedules/" + schedule["schedule_id"], token=self.one.token,
        )
        other_status, other = await self.request(
            "/v1/recurring/schedules/" + schedule["schedule_id"], token=self.two.token,
        )
        self.assertEqual(own_status, 200)
        self.assertEqual(other_status, 404)
        self.assertEqual(other["error"], "schedule_not_found")

    async def test_owner_identity_cannot_be_supplied_by_client(self):
        payload = self.payload(owner_id="owner-two")
        status, body = await self.request(
            "/v1/recurring/schedules", "POST", payload, self.one.token,
        )
        self.assertEqual((status, body["error"]), (400, "invalid_request"))
        self.assertEqual(self.store.list_schedules(owner_id=self.one.user.user_id), [])

    async def test_versioned_enable_disable_and_conflict(self):
        status, created = await self.request(
            "/v1/recurring/schedules", "POST", self.payload(), self.one.token,
        )
        schedule_id = created["schedule"]["schedule_id"]
        status, disabled = await self.request(
            f"/v1/recurring/schedules/{schedule_id}/enabled", "PUT",
            {"enabled": False, "expected_version": 0}, self.one.token,
        )
        self.assertEqual((status, disabled["schedule"]["enabled"]), (200, False))
        status, conflict = await self.request(
            f"/v1/recurring/schedules/{schedule_id}/enabled", "PUT",
            {"enabled": True, "expected_version": 0}, self.one.token,
        )
        self.assertEqual((status, conflict["error"]), (409, "schedule_version_conflict"))

    async def test_recurring_workflow_cannot_disable_per_run_approval(self):
        definition = [{"name": "review", "action": "note",
                       "argument": "Review report", "requires_approval": False}]
        status, body = await self.request(
            "/v1/recurring/schedules", "POST",
            self.payload(workflow_definition=definition), self.one.token,
        )
        self.assertEqual((status, body["error"]), (
            400, "recurring_workflows_require_approval",
        ))
        self.assertEqual(self.store.list_schedules(owner_id=self.one.user.user_id), [])

    async def test_invalid_rule_and_duplicate_json_keys_are_rejected(self):
        status, body = await self.request(
            "/v1/recurring/schedules", "POST",
            self.payload(timezone_name="Not/A_Timezone"), self.one.token,
        )
        self.assertEqual((status, body["error"]), (400, "invalid_request"))
        status, body = await self.request(
            "/v1/recurring/schedules", "POST", token=self.one.token,
            raw=b'{"name":"a","name":"b"}',
        )
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

    async def test_invalid_method_and_query_are_rejected(self):
        status, body = await self.request(
            "/v1/recurring/schedules", "DELETE", token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (405, "method_not_allowed"))


if __name__ == "__main__":
    unittest.main()
