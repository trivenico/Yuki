import io
import unittest

from automation.webhook_notification_adapter import (
    WebhookNotificationAdapter, WebhookNotificationDeliveryError,
)


class FakeSocket:
    def __init__(self, response=b"HTTP/1.1 204 No Content\\r\\nContent-Length: 0\\r\\n\\r\\n"):
        self.response = response
        self.sent = b""
        self.closed = False
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value

    def sendall(self, data):
        self.sent += data

    def makefile(self, mode):
        return io.BytesIO(self.response)

    def close(self):
        self.closed = True


class FakeTLS:
    def __init__(self):
        self.hostnames = []

    def wrap_socket(self, sock, server_hostname):
        self.hostnames.append(server_hostname)
        return sock


class WebhookNotificationAdapterTests(unittest.TestCase):
    def setUp(self):
        self.socket = FakeSocket()
        self.tls = FakeTLS()
        self.connects = []
        self.secrets = []
        self.resolutions = []
        self.adapter = WebhookNotificationAdapter(
            resolve_destination=lambda _: {
                "url": "https://hooks.example.test/yuki/alerts",
                "secret_id": "webhook-prod",
            },
            resolve_secret=lambda ref: self.secrets.append(ref) or "signing-secret",
            allowed_hosts={"hooks.example.test"},
            resolve_addresses=lambda host, port: self.resolutions.append((host, port)) or ["93.184.216.34"],
            connect=lambda address, timeout: self.connects.append((address, timeout)) or self.socket,
            tls_context=self.tls,
        )
        self.payload = {
            "event_id": "a" * 32, "alert_id": "b" * 32,
            "alert_type": "stale_cycles", "transition": "opened",
            "observed_value": 2, "threshold": 1, "created_at": 100,
        }
        self.key = "a" * 32 + ":ops-webhook"

    def test_posts_signed_payload_to_pinned_https_target(self):
        self.assertTrue(self.adapter("ops-webhook", "webhook", self.payload, self.key))
        self.assertEqual(self.resolutions, [("hooks.example.test", 443)])
        self.assertEqual(self.connects, [(("93.184.216.34", 443), 5.0)])
        self.assertEqual(self.tls.hostnames, ["hooks.example.test"])
        request = self.socket.sent.decode("utf-8")
        self.assertTrue(request.startswith("POST /yuki/alerts HTTP/1.1\\r\\n"))
        self.assertIn("Host: hooks.example.test\\r\\n", request)
        self.assertIn("Idempotency-Key: " + self.key + "\\r\\n", request)
        self.assertIn("X-Yuki-Signature: sha256=", request)
        self.assertEqual(self.secrets, ["webhook-prod"])
        self.assertTrue(self.socket.closed)

    def test_rejects_non_public_dns_answers_before_secret_or_connect(self):
        adapter = WebhookNotificationAdapter(
            resolve_destination=lambda _: {
                "url": "https://hooks.example.test/notify", "secret_id": "webhook-prod",
            },
            resolve_secret=lambda _: self.fail("secret must not be read"),
            allowed_hosts={"hooks.example.test"},
            resolve_addresses=lambda *_: ["127.0.0.1"],
            connect=lambda *args, **kwargs: self.fail("socket must not be opened"),
            tls_context=self.tls,
        )
        with self.assertRaises(WebhookNotificationDeliveryError):
            adapter("ops-webhook", "webhook", self.payload, self.key)

    def test_rejects_unapproved_hosts_and_unsafe_url_shapes(self):
        for url in (
            "http://hooks.example.test/notify",
            "https://attacker.example/notify",
            "https://user:pass@hooks.example.test/notify",
            "https://hooks.example.test:8443/notify",
            "https://hooks.example.test/notify?token=x",
        ):
            adapter = WebhookNotificationAdapter(
                resolve_destination=lambda _, value=url: {
                    "url": value, "secret_id": "webhook-prod",
                },
                resolve_secret=lambda _: self.fail("secret must not be read"),
                allowed_hosts={"hooks.example.test"},
                resolve_addresses=lambda *_: self.fail("DNS must not be called"),
                connect=lambda *args, **kwargs: self.fail("socket must not be opened"),
                tls_context=self.tls,
            )
            with self.subTest(url=url), self.assertRaises(ValueError):
                adapter("ops-webhook", "webhook", self.payload, self.key)

    def test_redirect_is_rejected_and_never_followed(self):
        socket = FakeSocket(b"HTTP/1.1 302 Found\\r\\nLocation: https://attacker.example/\\r\\nContent-Length: 0\\r\\n\\r\\n")
        adapter = WebhookNotificationAdapter(
            resolve_destination=lambda _: {
                "url": "https://hooks.example.test/notify", "secret_id": "webhook-prod",
            },
            resolve_secret=lambda _: "signing-secret",
            allowed_hosts={"hooks.example.test"},
            resolve_addresses=lambda *_: ["93.184.216.34"],
            connect=lambda *args, **kwargs: socket,
            tls_context=self.tls,
        )
        with self.assertRaisesRegex(WebhookNotificationDeliveryError, "rejected"):
            adapter("ops-webhook", "webhook", self.payload, self.key)
        self.assertTrue(socket.closed)

    def test_rejects_wrong_channel_and_malformed_payload(self):
        self.assertFalse(self.adapter("ops-webhook", "email", self.payload, self.key))
        with self.assertRaises(ValueError):
            self.adapter("ops-webhook", "webhook", {"token": "secret"}, self.key)
        with self.assertRaises(ValueError):
            self.adapter("ops-webhook", "webhook", self.payload, "invalid")


if __name__ == "__main__":
    unittest.main()
