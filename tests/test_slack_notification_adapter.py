import json
import unittest

from automation.slack_notification_adapter import (
    SlackNotificationAdapter, SlackNotificationDeliveryError,
)


class FakeResponse:
    def __init__(self, status=200, body=b'{"ok":true}'):
        self.status = status
        self.body = body

    def read(self, size=-1):
        return self.body[:size]


class FakeConnection:
    def __init__(self, host, timeout, context, response=None):
        self.host = host
        self.timeout = timeout
        self.context = context
        self.response = response or FakeResponse()
        self.request_args = None
        self.closed = False

    def request(self, *args, **kwargs):
        self.request_args = (args, kwargs)

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


class SlackNotificationAdapterTests(unittest.TestCase):
    def setUp(self):
        self.connections = []
        self.secrets = []
        def factory(host, **kwargs):
            conn = FakeConnection(host, **kwargs)
            self.connections.append(conn)
            return conn
        self.adapter = SlackNotificationAdapter(
            resolve_destination=lambda destination: {
                "channel_id": "C0123456789", "secret_id": "slack-prod",
            },
            resolve_secret=lambda secret_id: self.secrets.append(secret_id) or "xoxb-1234567890",
            connection_factory=factory,
        )
        self.payload = {
            "event_id": "a" * 32, "alert_id": "b" * 32,
            "alert_type": "stale_cycles", "transition": "opened",
            "observed_value": 2, "threshold": 1, "created_at": 100,
        }

    def test_posts_sanitized_message_to_fixed_slack_endpoint(self):
        result = self.adapter("ops-slack", "slack", self.payload, "a" * 32 + ":ops-slack")
        self.assertTrue(result)
        conn = self.connections[0]
        self.assertEqual(conn.host, "slack.com")
        args, kwargs = conn.request_args
        self.assertEqual(args[:2], ("POST", "/api/chat.postMessage"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer xoxb-1234567890")
        body = json.loads(kwargs["body"])
        self.assertEqual(body["channel"], "C0123456789")
        self.assertIn("Stale OAuth refresh cycles", body["text"])
        self.assertNotIn("token", body)
        self.assertEqual(self.secrets, ["slack-prod"])
        self.assertTrue(conn.closed)

    def test_rejects_untrusted_destination_and_secret(self):
        adapter = SlackNotificationAdapter(
            resolve_destination=lambda _: {"channel_id": "C0123456789", "secret_id": "slack-prod"},
            resolve_secret=lambda _: "not-a-token",
            connection_factory=lambda *args, **kwargs: self.fail("network must not be called"),
        )
        with self.assertRaises(SlackNotificationDeliveryError):
            adapter("ops-slack", "slack", self.payload, "a" * 32 + ":ops-slack")

    def test_rejects_provider_failure_without_leaking_response(self):
        connections = []
        def factory(host, **kwargs):
            conn = FakeConnection(host, response=FakeResponse(200, b'{"ok":false,"error":"invalid_auth"}'), **kwargs)
            connections.append(conn)
            return conn
        adapter = SlackNotificationAdapter(
            resolve_destination=lambda _: {"channel_id": "C0123456789", "secret_id": "slack-prod"},
            resolve_secret=lambda _: "xoxb-1234567890",
            connection_factory=factory,
        )
        with self.assertRaisesRegex(SlackNotificationDeliveryError, "rejected"):
            adapter("ops-slack", "slack", self.payload, "a" * 32 + ":ops-slack")
        self.assertTrue(connections[0].closed)

    def test_rejects_oversized_response_and_wrong_channel(self):
        adapter = SlackNotificationAdapter(
            resolve_destination=lambda _: {"channel_id": "C0123456789", "secret_id": "slack-prod"},
            resolve_secret=lambda _: "xoxb-1234567890",
            connection_factory=lambda *args, **kwargs: FakeConnection(
                args[0], response=FakeResponse(200, b"x" * 17000), **kwargs,
            ),
            response_limit=1024,
        )
        with self.assertRaises(SlackNotificationDeliveryError):
            adapter("ops-slack", "slack", self.payload, "a" * 32 + ":ops-slack")
        self.assertFalse(adapter("ops-slack", "email", self.payload, "a" * 32 + ":ops-slack"))

    def test_rejects_malformed_payload_and_idempotency_key(self):
        with self.assertRaises(ValueError):
            self.adapter("ops-slack", "slack", {"token": "secret"}, "bad")
        with self.assertRaises(ValueError):
            self.adapter("ops-slack", "slack", self.payload, "bad")


if __name__ == "__main__":
    unittest.main()
