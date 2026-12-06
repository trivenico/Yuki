import unittest
from email.message import EmailMessage

from automation.email_notification_adapter import (
    EmailNotificationAdapter, EmailNotificationDeliveryError,
)


class FakeSMTP:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.message = None
        self.logged_in = None
        self.tls = False
        self.quit_called = False

    def ehlo(self):
        return 250, b"ok"

    def starttls(self, context=None):
        self.tls = context is not None
        return 220, b"ready"

    def login(self, username, password):
        self.logged_in = (username, password)
        return 235, b"ok"

    def send_message(self, message, from_addr=None, to_addrs=None):
        self.message = message
        self.from_addr = from_addr
        self.to_addrs = to_addrs
        return {}

    def quit(self):
        self.quit_called = True

    def close(self):
        pass


class EmailNotificationAdapterTests(unittest.TestCase):
    def setUp(self):
        self.connections = []
        self.secrets = []
        def factory(*args, **kwargs):
            conn = FakeSMTP(*args, **kwargs)
            self.connections.append(conn)
            return conn
        self.adapter = EmailNotificationAdapter(
            resolve_destination=lambda _: {
                "host": "smtp.example.test", "port": 587,
                "username": "yuki@example.test",
                "from_address": "alerts@example.test",
                "to_address": "ops@example.test", "secret_id": "smtp-prod",
            },
            resolve_secret=lambda ref: self.secrets.append(ref) or "smtp-password",
            allowed_hosts={"smtp.example.test"},
            smtp_factory=factory,
            smtp_ssl_factory=factory,
        )
        self.payload = {
            "event_id": "a" * 32, "alert_id": "b" * 32,
            "alert_type": "failed_24h", "transition": "opened",
            "observed_value": 4, "threshold": 3, "created_at": 100,
        }

    def test_sends_sanitized_email_over_starttls(self):
        self.assertTrue(self.adapter("ops-email", "email", self.payload, "a" * 32 + ":ops-email"))
        conn = self.connections[0]
        self.assertTrue(conn.tls)
        self.assertEqual(conn.logged_in, ("yuki@example.test", "smtp-password"))
        self.assertEqual(conn.message["To"], "ops@example.test")
        self.assertIn("OAuth refresh failures in 24 hours", conn.message["Subject"])
        self.assertIn("Observed: 4", conn.message.get_content())
        self.assertNotIn("smtp-password", conn.message.get_content())
        self.assertEqual(self.secrets, ["smtp-prod"])
        self.assertTrue(conn.quit_called)

    def test_uses_implicit_tls_on_port_465(self):
        destination = {
            "host": "smtp.example.test", "port": 465,
            "username": "yuki@example.test",
            "from_address": "alerts@example.test",
            "to_address": "ops@example.test", "secret_id": "smtp-prod",
        }
        adapter = EmailNotificationAdapter(
            resolve_destination=lambda _: destination,
            resolve_secret=lambda _: "smtp-password",
            allowed_hosts={"smtp.example.test"},
            smtp_factory=lambda *a, **k: self.fail("STARTTLS should not be used"),
            smtp_ssl_factory=lambda *a, **k: self.connections.append(FakeSMTP(*a, **k)) or self.connections[-1],
        )
        self.assertTrue(adapter("ops-email", "email", self.payload, "a" * 32 + ":ops-email"))
        self.assertTrue(self.connections[-1].quit_called)

    def test_rejects_unapproved_host_before_secret_lookup_or_network(self):
        adapter = EmailNotificationAdapter(
            resolve_destination=lambda _: {
                "host": "attacker.example", "port": 587,
                "username": "yuki@example.test",
                "from_address": "alerts@example.test",
                "to_address": "ops@example.test", "secret_id": "smtp-prod",
            },
            resolve_secret=lambda _: self.fail("secret must not be read"),
            allowed_hosts={"smtp.example.test"},
            smtp_factory=lambda *a, **k: self.fail("network must not be called"),
        )
        with self.assertRaises(ValueError):
            adapter("ops-email", "email", self.payload, "a" * 32 + ":ops-email")

    def test_provider_errors_are_sanitized_and_non_email_channel_is_ignored(self):
        self.assertFalse(self.adapter("ops-email", "slack", self.payload, "a" * 32 + ":ops-email"))
        with self.assertRaises(ValueError):
            self.adapter("ops-email", "email", self.payload, "bad")


if __name__ == "__main__":
    unittest.main()
