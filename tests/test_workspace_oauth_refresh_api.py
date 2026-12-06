import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from api.workspace_oauth_refresh import AuthenticatedWorkspaceOAuthRefreshAPI
from automation.workspace_oauth_refresh_ledger import WorkspaceOAuthRefreshLedger
from automation.provider_rate_limit_ledger import ProviderRateLimitLedger
from automation.workspace_oauth_refresh_alerts import WorkspaceOAuthRefreshAlertService
from automation.workspace_oauth_refresh_observability import WorkspaceOAuthRefreshObservability
from automation.workspace_oauth_notification_outbox import WorkspaceOAuthNotificationOutbox
from core.auth import BuiltInAuthService


class Downstream:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b""})


class WorkspaceOAuthRefreshAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.db"), password_iterations=100_000)
        self.auth.bootstrap_admin("operator", "a secure operator password")
        session = self.auth.authenticate("operator", "a secure operator password")
        self.token = session.token
        self.actor = self.auth.resolve_session(self.token)
        self.workspace = "ws-" + "d" * 24
        self.now = [1000]
        self.ledger = WorkspaceOAuthRefreshLedger(
            str(root / "refresh.db"),
            authorize=lambda actor, action, workspace: (
                actor.user_id == self.actor.user_id
                and workspace == self.workspace
                and action in {"integrations:manage", "integrations:read", "workspace:audit:read"}
            ),
            clock=lambda: self.now[0],
            reauthorization_check=lambda actor, workspace, provider, account: (
                actor.user_id == self.actor.user_id
                and workspace == self.workspace
                and provider == "sample" and account == "acct-1"
            ),
        )
        self.ledger.configure(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="sample", account_id="acct-1", next_run_at=1000,
        )
        self.rate_limiter = ProviderRateLimitLedger(
            str(root / "provider-limits.db"), policies={"sample": (5, 0.5)},
            clock=lambda: self.now[0],
        )
        self.alert_service = WorkspaceOAuthRefreshAlertService(
            observability=WorkspaceOAuthRefreshObservability(refresh_ledger=self.ledger),
            database_path=str(root / "refresh.db"),
            authorize=lambda actor, action, workspace: (
                actor.user_id == self.actor.user_id and workspace == self.workspace
                and action in {"integrations:manage", "integrations:read"}
            ),
            clock=lambda: self.now[0],
        )
        self.outbox = WorkspaceOAuthNotificationOutbox(
            database_path=str(root / "refresh.db"),
            authorize=lambda actor, action, workspace: (
                actor.user_id == self.actor.user_id and workspace == self.workspace
                and action in {"integrations:manage", "integrations:read"}
            ),
            destinations_for_workspace=lambda actor, workspace: [
                {"destination_id": "ops", "channel": "slack"},
            ],
            deliver=lambda destination, channel, payload, key: True,
            clock=lambda: self.now[0],
        )
        self.api = AuthenticatedWorkspaceOAuthRefreshAPI(
            Downstream(), self.auth, self.ledger, rate_limiter=self.rate_limiter,
            alert_service=self.alert_service, notification_outbox=self.outbox,
        )

    def request(self, path, payload=None, token=None, method='POST'):
        async def run():
            sent, consumed = [], False
            body = json.dumps(payload).encode() if payload is not None else b""
            async def receive():
                nonlocal consumed
                if consumed:
                    return {"type": "http.disconnect"}
                consumed = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            headers = [] if token is None else [(b"authorization", ("Bearer " + token).encode())]
            await self.api({"type": "http", "method": method, "path": path, "headers": headers}, receive, send)
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def test_stale_resolution_never_retries_and_requires_fresh_authorization(self):
        cycle = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="sample", account_id="acct-1",
        )
        self.now[0] += 60
        self.ledger.mark_stale(
            actor=self.actor, workspace_id=self.workspace, older_than_seconds=30,
        )
        path = f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-cycles/{cycle}/resolve"
        status, body = self.request(path, token=self.token)
        self.assertEqual(status, 200)
        self.assertFalse(body["automatic_retry"])
        self.assertTrue(body["reauthorization_required"])
        self.assertEqual(self.ledger.due(actor=self.actor, workspace_id=self.workspace), ())

    def test_dashboard_and_audit_are_workspace_authorized(self):
        status, body = self.request(
            f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-dashboard",
            token=self.token, method="GET",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["schedules"][0]["provider_id"], "sample")
        self.assertNotIn("access_token", body)
        self.assertEqual(body["provider_quotas"]["sample"]["capacity"], 5)
        self.assertEqual(body["provider_quotas"]["sample"]["available_tokens"], 5.0)
        cycle = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="sample", account_id="acct-1",
        )
        self.now[0] += 60
        self.ledger.mark_stale(actor=self.actor, workspace_id=self.workspace, older_than_seconds=30)
        path = f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-cycles/{cycle}/resolve"
        self.assertEqual(self.request(path, token=self.token)[0], 200)
        status, audit = self.request(
            f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-audit",
            token=self.token, method="GET",
        )
        self.assertEqual(status, 200)
        self.assertEqual(audit["events"][0]["action"], "stale_cycle.quarantined")
        self.assertEqual(audit["events"][0]["actor_id"], self.actor.user_id)

    def test_member_dashboard_does_not_expose_provider_wide_quota(self):
        original = self.ledger._authorize
        self.ledger._authorize = lambda actor, action, workspace: (
            actor.user_id == self.actor.user_id
            and workspace == self.workspace and action == "integrations:read"
        )
        try:
            status, body = self.request(
                f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-dashboard",
                token=self.token, method="GET",
            )
        finally:
            self.ledger._authorize = original
        self.assertEqual(status, 200)
        self.assertEqual(body["provider_quotas"], {})

    def test_authenticated_notification_dispatch(self):
        with sqlite3.connect(self.ledger.database_path) as db:
            db.execute("""INSERT INTO workspace_oauth_refresh_alert_events
                (event_id,alert_id,workspace_id,alert_type,transition,observed_value,threshold,created_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                ("a" * 32, "b" * 32, self.workspace, "stale_cycles", "opened", 1, 1, self.now[0]))
        event = {
            "event_id": "a" * 32, "alert_id": "b" * 32,
            "alert_type": "stale_cycles", "transition": "opened",
            "observed_value": 1, "threshold": 1, "created_at": self.now[0],
        }
        self.outbox.enqueue_events(actor=self.actor, workspace_id=self.workspace, events=[event])
        path = f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-notifications/dispatch"
        status, body = self.request(path, token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(body["delivered"], 1)

        status, deliveries = self.request(
            f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-notifications",
            token=self.token, method="GET",
        )
        self.assertEqual(status, 200)
        self.assertEqual(deliveries["deliveries"][0]["status"], "delivered")
        self.assertNotIn("payload_json", deliveries["deliveries"][0])

    def test_alert_evaluation_is_deduplicated_and_readable(self):
        cycle = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="sample", account_id="acct-1",
        )
        self.now[0] += 60
        self.ledger.mark_stale(actor=self.actor, workspace_id=self.workspace, older_than_seconds=30)
        evaluate = f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-alerts/evaluate"
        self.assertEqual(self.request(evaluate, token=self.token)[0], 200)
        self.assertEqual(self.request(evaluate, token=self.token)[1]["opened"], 0)
        listing = f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-alerts"
        status, body = self.request(listing, token=self.token, method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(body["alerts"][0]["alert_type"], "stale_cycles")
        self.assertEqual(body["alerts"][0]["status"], "active")

        history = f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-alert-events"
        status, events = self.request(history, token=self.token, method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(events["events"][0]["transition"], "opened")

    def test_requires_live_session_and_strict_payload(self):
        path = f"/v1/workspaces/{self.workspace}/integrations/oauth/refresh-schedules/sample/acct-1/reauthorize"
        status, body = self.request(path, {"expected_updated_at": 1000, "next_run_at": 1100})
        self.assertEqual(status, 401)
        status, body = self.request(path, {"expected_updated_at": True, "next_run_at": 1100}, self.token)
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
