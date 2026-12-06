import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.workspace_oauth_notification_outbox import WorkspaceOAuthNotificationOutbox


class WorkspaceOAuthNotificationOutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "refresh.db")
        self.workspace = "ws-" + "a" * 24
        self.actor = SimpleNamespace(user_id="owner")
        self.now = [100]
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE workspace_oauth_refresh_alert_events (
                event_id TEXT PRIMARY KEY, alert_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                alert_type TEXT NOT NULL, transition TEXT NOT NULL,
                observed_value INTEGER NOT NULL, threshold INTEGER NOT NULL, created_at INTEGER NOT NULL
            )""")
            db.execute(
                "INSERT INTO workspace_oauth_refresh_alert_events VALUES(?,?,?,?,?,?,?,?)",
                ("a" * 32, "b" * 32, self.workspace, "stale_cycles", "opened", 1, 1, 99),
            )
        self.calls = []
        self.results = [False, True]
        self.outbox = WorkspaceOAuthNotificationOutbox(
            database_path=self.path,
            authorize=lambda actor, action, workspace: (
                actor is self.actor and workspace in {self.workspace, "ws-" + "c" * 24}
                and action in {"integrations:manage", "integrations:read"}
            ),
            destinations_for_workspace=lambda actor, workspace: [
                {"destination_id": "ops-email", "channel": "email"},
                {"destination_id": "ops-slack", "channel": "slack"},
            ],
            deliver=self.deliver,
            clock=lambda: self.now[0],
            max_attempts=3,
        )

    def deliver(self, destination_id, channel, payload, idempotency_key):
        self.calls.append((destination_id, channel, payload, idempotency_key))
        return self.results.pop(0) if self.results else True

    def event(self):
        return {
            "event_id": "a" * 32, "alert_id": "b" * 32,
            "alert_type": "stale_cycles", "transition": "opened",
            "observed_value": 1, "threshold": 1, "created_at": 99,
        }

    def test_enqueue_is_idempotent_and_dispatch_retries(self):
        first = self.outbox.enqueue_events(
            actor=self.actor, workspace_id=self.workspace, events=[self.event()],
        )
        second = self.outbox.enqueue_events(
            actor=self.actor, workspace_id=self.workspace, events=[self.event()],
        )
        self.assertEqual(first, {"queued": 2, "destinations": 2})
        self.assertEqual(second, {"queued": 0, "destinations": 2})
        report = self.outbox.dispatch_due(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(report, {"claimed": 2, "delivered": 1, "retried": 1, "dead": 0, "lease_lost": 0})
        self.assertNotEqual(self.calls[0][3], self.calls[1][3])
        self.now[0] += 10
        report = self.outbox.dispatch_due(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(report, {"claimed": 1, "delivered": 1, "retried": 0, "dead": 0, "lease_lost": 0})
        with sqlite3.connect(self.path) as db:
            statuses = [r[0] for r in db.execute(
                "SELECT status FROM workspace_oauth_notification_outbox ORDER BY destination_id"
            )]
        self.assertEqual(statuses, ["delivered", "delivered"])

    def test_rejects_payload_spoofing_and_cross_workspace_event(self):
        forged = dict(self.event(), observed_value=999)
        with self.assertRaises(ValueError):
            self.outbox.enqueue_events(
                actor=self.actor, workspace_id=self.workspace, events=[forged],
            )
        # The actor is authorized for the second workspace, but the event is not.
        with self.assertRaises(ValueError):
            self.outbox.enqueue_events(
                actor=self.actor, workspace_id="ws-" + "c" * 24, events=[self.event()],
            )

    def test_denies_unauthorized_dispatch_and_bounds_batches(self):
        with self.assertRaises(PermissionError):
            self.outbox.dispatch_due(actor=object(), workspace_id=self.workspace)
        with self.assertRaises(ValueError):
            self.outbox.dispatch_due(actor=self.actor, workspace_id=self.workspace, limit=101)

    def test_exhausted_retries_move_to_dead_letter(self):
        failing = WorkspaceOAuthNotificationOutbox(
            database_path=self.path,
            authorize=lambda actor, action, workspace: actor is self.actor and workspace == self.workspace,
            destinations_for_workspace=lambda actor, workspace: [
                {"destination_id": "dead-letter-test", "channel": "webhook"},
            ],
            deliver=lambda *args: False,
            clock=lambda: self.now[0],
            max_attempts=2,
        )
        failing.enqueue_events(actor=self.actor, workspace_id=self.workspace, events=[self.event()])
        first = failing.dispatch_due(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(first["retried"], 1)
        self.now[0] += 5
        second = failing.dispatch_due(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(second["dead"], 1)
        row = failing.list_deliveries(actor=self.actor, workspace_id=self.workspace)[0]
        self.assertEqual(row["status"], "dead")
        self.assertEqual(row["last_error_category"], "delivery_failed")
        self.assertNotIn("secret", row)

    def test_rejects_untrusted_or_duplicate_destinations(self):
        bad = WorkspaceOAuthNotificationOutbox(
            database_path=self.path,
            authorize=lambda *args: True,
            destinations_for_workspace=lambda *args: [
                {"destination_id": "same", "channel": "webhook"},
                {"destination_id": "same", "channel": "email"},
            ],
            deliver=self.deliver, clock=lambda: self.now[0],
        )
        with self.assertRaises(ValueError):
            bad.enqueue_events(actor=self.actor, workspace_id=self.workspace, events=[self.event()])


if __name__ == "__main__":
    unittest.main()
