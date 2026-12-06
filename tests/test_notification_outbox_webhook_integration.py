import hashlib
import hmac
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.notification_delivery_router import NotificationDeliveryRouter
from automation.webhook_notification_adapter import WebhookNotificationAdapter
from automation.workspace_oauth_notification_outbox import WorkspaceOAuthNotificationOutbox


class FakeSocket:
    def __init__(self):
        self.response = b"HTTP/1.1 204 No Content\\r\\nContent-Length: 0\\r\\n\\r\\n"
        self.sent = b""
        self.closed = False

    def settimeout(self, timeout):
        self.timeout = timeout

    def sendall(self, data):
        self.sent += data

    def makefile(self, mode):
        return io.BytesIO(self.response)

    def close(self):
        self.closed = True


class FakeTLS:
    def wrap_socket(self, sock, server_hostname):
        self.hostname = server_hostname
        return sock


class NotificationOutboxWebhookIntegrationTests(unittest.TestCase):
    def test_persisted_alert_is_delivered_through_router_and_signed_webhook(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "notifications.db")
            workspace = "ws-" + "w" * 24
            actor = object()
            event = {
                "event_id": "a" * 32,
                "alert_id": "b" * 32,
                "alert_type": "stale_cycles",
                "transition": "opened",
                "observed_value": 3,
                "threshold": 1,
                "created_at": 1234,
            }
            with sqlite3.connect(database) as db:
                db.execute("""CREATE TABLE workspace_oauth_refresh_alert_events (
                    event_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
                    alert_id TEXT NOT NULL, alert_type TEXT NOT NULL,
                    transition TEXT NOT NULL, observed_value INTEGER NOT NULL,
                    threshold INTEGER NOT NULL, created_at INTEGER NOT NULL
                )""")
                db.execute("""INSERT INTO workspace_oauth_refresh_alert_events
                    VALUES(?,?,?,?,?,?,?,?)""", (
                    event["event_id"], workspace, event["alert_id"],
                    event["alert_type"], event["transition"],
                    event["observed_value"], event["threshold"], event["created_at"],
                ))

            network_socket = FakeSocket()
            tls = FakeTLS()
            secret_reads = []
            webhook = WebhookNotificationAdapter(
                resolve_destination=lambda destination_id: {
                    "url": "https://hooks.example.test/yuki/alerts",
                    "secret_id": "host-secret-ref",
                } if destination_id == "ops-webhook" else None,
                resolve_secret=lambda secret_ref: secret_reads.append(secret_ref) or "test-signing-secret",
                allowed_hosts={"hooks.example.test"},
                resolve_addresses=lambda host, port: ["93.184.216.34"],
                connect=lambda address, timeout: network_socket,
                tls_context=tls,
            )
            router = NotificationDeliveryRouter(adapters={"webhook": webhook})
            outbox = WorkspaceOAuthNotificationOutbox(
                database_path=database,
                authorize=lambda principal, action, workspace_id: (
                    principal is actor and action in {"integrations:manage", "integrations:read"}
                    and workspace_id == workspace
                ),
                destinations_for_workspace=lambda principal, workspace_id: [
                    {"destination_id": "ops-webhook", "channel": "webhook"},
                ],
                deliver=router,
                clock=lambda: 2000,
            )

            self.assertEqual(
                outbox.enqueue_events(actor=actor, workspace_id=workspace, events=[event]),
                {"queued": 1, "destinations": 1},
            )
            report = outbox.dispatch_due(actor=actor, workspace_id=workspace)
            self.assertEqual(report, {
                "claimed": 1, "delivered": 1, "retried": 0, "dead": 0, "lease_lost": 0,
            })
            self.assertEqual(secret_reads, ["host-secret-ref"])
            self.assertEqual(tls.hostname, "hooks.example.test")
            self.assertTrue(network_socket.closed)

            headers, body = network_socket.sent.split(b"\\r\\n\\r\\n", 1)
            self.assertIn(b"POST /yuki/alerts HTTP/1.1", headers)
            self.assertIn(b"Idempotency-Key: " + (event["event_id"] + ":ops-webhook").encode(), headers)
            signature_line = next(
                line for line in headers.split(b"\\r\\n")
                if line.startswith(b"X-Yuki-Signature: sha256=")
            )
            signature = signature_line.split(b"=", 1)[1].decode("ascii")
            expected = hmac.new(
                b"test-signing-secret", body, hashlib.sha256,
            ).hexdigest()
            self.assertTrue(hmac.compare_digest(signature, expected))
            self.assertEqual(json.loads(body), event)
            delivery = outbox.list_deliveries(actor=actor, workspace_id=workspace)[0]
            self.assertEqual(delivery["status"], "delivered")
            self.assertNotIn("secret", delivery)


if __name__ == "__main__":
    unittest.main()
