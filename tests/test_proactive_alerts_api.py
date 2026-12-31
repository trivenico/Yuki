"""Authenticated API tests for owner-scoped proactive alert lifecycle."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.proactive_alerts import AuthenticatedProactiveAlertsAPI
from core.auth import BuiltInAuthService
from core.proactive_alerts import ProactiveAlertStore
from core.proactive_preferences import ProactiveNotificationPreferences
from types import SimpleNamespace


class ProactiveAlertsAPITests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        self.auth.create_account("owner-a", "correct-horse-battery")
        self.owner = self.auth.authenticate("owner-a", "correct-horse-battery")
        self.auth.create_account("owner-b", "another-correct-horse")
        self.other = self.auth.authenticate("owner-b", "another-correct-horse")
        self.store = ProactiveAlertStore(root / "alerts.sqlite3")
        self.delegated = []
        async def app(scope, receive, send):
            self.delegated.append(scope["path"])
            await self._respond(send, 204, {})
        self.app = AuthenticatedProactiveAlertsAPI(app, self.auth, self.store)

    def tearDown(self):
        self.tempdir.cleanup()

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload).encode()
        await send({
            "type": "http.response.start", "status": status,
            "headers": [(b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})

    def request(self, method, path, payload=None, token=None):
        body = json.dumps(payload).encode() if payload is not None else b""
        scope = {
            "type": "http", "method": method, "path": path,
            "headers": ([(b"authorization", f"Bearer {token}".encode())] if token else []),
        }
        sent = []
        consumed = False
        async def receive():
            nonlocal consumed
            if consumed:
                return {"type": "http.request", "body": b"", "more_body": False}
            consumed = True
            return {"type": "http.request", "body": body, "more_body": False}
        async def send(message):
            sent.append(message)
        asyncio.run(self.app(scope, receive, send))
        status = next(item["status"] for item in sent if item["type"] == "http.response.start")
        raw = b"".join(item.get("body", b"") for item in sent if item["type"] == "http.response.body")
        return status, (json.loads(raw) if raw else {})

    def test_authentication_required_and_owner_scoped_lifecycle(self):
        observed = self.store.observe(
            owner_id=self.owner.user.user_id, category="task.failed",
            subject="private-task", message="Private failure.",
            notifications_enabled=False,
        )
        alert_id = observed["fingerprint"]
        status, _ = self.request("GET", "/v1/proactive/alerts")
        self.assertEqual(status, 401)
        status, data = self.request("GET", "/v1/proactive/alerts", token=self.owner.token)
        self.assertEqual(status, 200)
        self.assertEqual(data["alerts"][0]["alert_id"], alert_id)
        status, data = self.request(
            "POST", f"/v1/proactive/alerts/{alert_id}/acknowledge",
            {"expected_version": 1}, self.owner.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["alert"]["status"], "acknowledged")
        status, data = self.request(
            "POST", f"/v1/proactive/alerts/{alert_id}/resolve",
            {"expected_version": 2}, self.owner.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["alert"]["status"], "resolved")

    def test_other_owner_cannot_read_or_transition_alert(self):
        observed = self.store.observe(
            owner_id=self.owner.user.user_id, category="task.failed",
            subject="owner-private", message="Private.",
            notifications_enabled=False,
        )
        alert_id = observed["fingerprint"]
        status, data = self.request(
            "POST", f"/v1/proactive/alerts/{alert_id}/acknowledge",
            {"expected_version": 1}, self.other.token,
        )
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "alert_not_found")
        status, data = self.request("GET", "/v1/proactive/alerts", token=self.other.token)
        self.assertEqual(status, 200)
        self.assertEqual(data["alerts"], [])

    def test_forged_owner_and_stale_version_are_rejected(self):
        observed = self.store.observe(
            owner_id=self.owner.user.user_id, category="task.failed",
            subject="stale-task", message="Stale.",
            notifications_enabled=False,
        )
        alert_id = observed["fingerprint"]
        status, data = self.request(
            "POST", f"/v1/proactive/alerts/{alert_id}/acknowledge",
            {"expected_version": 1, "owner_id": self.owner.user.user_id}, self.owner.token,
        )
        self.assertEqual(status, 400)
        status, data = self.request(
            "POST", f"/v1/proactive/alerts/{alert_id}/acknowledge",
            {"expected_version": 2}, self.owner.token,
        )
        self.assertEqual(status, 409)

    def test_explicit_task_event_scan_creates_owner_scoped_alerts(self):
        preferences = ProactiveNotificationPreferences(
            Path(self.tempdir.name) / "preferences.sqlite3",
        )
        class FakeTaskRuntime:
            def list_task_summaries(inner, *, actor_id, limit):
                if actor_id != self.owner.user.user_id:
                    raise AssertionError("unexpected owner")
                return [SimpleNamespace(task_id="task-scan-1")]
            def recent_events(inner, *, actor_id, task_id, limit):
                if actor_id != self.owner.user.user_id or task_id != "task-scan-1":
                    raise AssertionError("unexpected task scope")
                return [SimpleNamespace(kind="task.failed", sequence=7)]
        self.app = AuthenticatedProactiveAlertsAPI(
            self.app.app, self.auth, self.store,
            task_runtime=FakeTaskRuntime(),
            proactive_preferences=preferences,
        )
        status, data = self.request(
            "POST", "/v1/proactive/alerts/scan", {}, self.owner.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["scan"]["scanned_tasks"], 1)
        self.assertEqual(data["scan"]["alerts_created"], 1)
        self.assertEqual(data["scan"]["notification_events_queued"], 0)
        rows = self.store.recent(owner_id=self.owner.user.user_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["subject"], "task-scan-1:7")

    def test_task_event_scan_requires_auth_and_is_explicit(self):
        status, data = self.request("POST", "/v1/proactive/alerts/scan", {})
        self.assertEqual(status, 401)
        self.assertEqual(data["error"], "authentication_required")

    def test_unrelated_routes_are_delegated(self):
        status, _ = self.request("GET", "/v1/health")
        self.assertEqual(status, 204)
        self.assertEqual(self.delegated, ["/v1/health"])


if __name__ == "__main__":
    unittest.main()
