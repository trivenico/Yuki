import unittest

from automation.notification_delivery_router import NotificationDeliveryRouter


class NotificationDeliveryRouterTests(unittest.TestCase):
    def test_routes_only_explicitly_configured_channels(self):
        calls = []
        def slack(destination, channel, payload, key):
            calls.append((destination, channel, key))
            return True
        router = NotificationDeliveryRouter(adapters={"slack": slack})
        self.assertTrue(router("ops", "slack", {"event_id": "e"}, "key"))
        self.assertFalse(router("ops", "email", {"event_id": "e"}, "key"))
        self.assertEqual(calls, [("ops", "slack", "key")])

    def test_adapter_failure_is_sanitized_as_delivery_failure(self):
        def failing(*args):
            raise RuntimeError("secret-bearing provider response")
        router = NotificationDeliveryRouter(adapters={"email": failing})
        self.assertFalse(router("ops", "email", {}, "key"))

    def test_rejects_untrusted_handler_configuration(self):
        with self.assertRaises(ValueError):
            NotificationDeliveryRouter(adapters={"shell": lambda *args: True})
        with self.assertRaises(ValueError):
            NotificationDeliveryRouter(adapters={"slack": None})


if __name__ == "__main__":
    unittest.main()
