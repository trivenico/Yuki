import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from core.notification_preferences import NotificationPreferenceStore


class NotificationPreferenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "preferences.sqlite"
        self.store = NotificationPreferenceStore(self.path)
        self.now = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)

    def tearDown(self):
        self.temp.cleanup()

    def test_no_consent_until_owner_opts_in_to_preprovisioned_channel(self):
        self.store.bind_authorized_channel(
            owner_id="owner-a", channel="email", destination_ref="mailbox:verified-1",
            now=self.now,
        )
        self.assertFalse(self.store.is_enabled(owner_id="owner-a", channel="email"))
        result = self.store.set_enabled(owner_id="owner-a", channel="email", enabled=True, now=self.now)
        self.assertTrue(result["enabled"])
        self.assertTrue(self.store.is_enabled(owner_id="owner-a", channel="email"))

    def test_cannot_enable_channel_without_host_authorization(self):
        with self.assertRaisesRegex(LookupError, "authorized_channel_not_found"):
            self.store.set_enabled(owner_id="owner-a", channel="push", enabled=True)


    def test_refreshing_same_authorized_destination_preserves_consent(self):
        self.store.bind_authorized_channel(
            owner_id="owner-a", channel="email", destination_ref="mailbox:verified",
            now=self.now,
        )
        self.store.set_enabled(owner_id="owner-a", channel="email", enabled=True, now=self.now)
        self.store.bind_authorized_channel(
            owner_id="owner-a", channel="email", destination_ref="mailbox:verified",
            now=self.now,
        )
        self.assertTrue(self.store.is_enabled(owner_id="owner-a", channel="email"))

    def test_rebinding_destination_revokes_previous_consent(self):
        self.store.bind_authorized_channel(
            owner_id="owner-a", channel="email", destination_ref="mailbox:one", now=self.now,
        )
        self.store.set_enabled(owner_id="owner-a", channel="email", enabled=True, now=self.now)
        self.store.bind_authorized_channel(
            owner_id="owner-a", channel="email", destination_ref="mailbox:two", now=self.now,
        )
        self.assertFalse(self.store.is_enabled(owner_id="owner-a", channel="email"))
        self.assertEqual(
            self.store.authorized_destination_ref(owner_id="owner-a", channel="email"),
            "mailbox:two",
        )

    def test_preferences_are_owner_scoped(self):
        self.store.bind_authorized_channel(
            owner_id="owner-a", channel="in_app", destination_ref="inbox:a", now=self.now,
        )
        self.store.set_enabled(owner_id="owner-a", channel="in_app", enabled=True, now=self.now)
        self.assertEqual(len(self.store.preferences(owner_id="owner-a")), 1)
        self.assertEqual(self.store.preferences(owner_id="owner-b"), [])

    def test_disable_is_immediate_and_idempotent(self):
        self.store.bind_authorized_channel(
            owner_id="owner-a", channel="push", destination_ref="push:device-a", now=self.now,
        )
        for _ in range(2):
            self.store.set_enabled(owner_id="owner-a", channel="push", enabled=False, now=self.now)
        self.assertFalse(self.store.is_enabled(owner_id="owner-a", channel="push"))

    def test_enabled_destination_lookup_requires_consent(self):
        self.store.bind_authorized_channel(
            owner_id="owner-a", channel="email", destination_ref="mailbox:verified",
            now=self.now,
        )
        self.assertIsNone(self.store.enabled_destination_ref(owner_id="owner-a", channel="email"))
        self.store.set_enabled(owner_id="owner-a", channel="email", enabled=True, now=self.now)
        self.assertEqual(
            self.store.enabled_destination_ref(owner_id="owner-a", channel="email"),
            "mailbox:verified",
        )
        self.store.set_enabled(owner_id="owner-a", channel="email", enabled=False, now=self.now)
        self.assertIsNone(self.store.enabled_destination_ref(owner_id="owner-a", channel="email"))

    def test_rejects_untrusted_channel_and_destination_input(self):
        with self.assertRaises(ValueError):
            self.store.bind_authorized_channel(
                owner_id="owner-a", channel="sms", destination_ref="+15551234567",
            )
        with self.assertRaises(ValueError):
            self.store.set_enabled(owner_id="owner-a", channel="email", enabled=1)

    def test_persists_across_store_reopen(self):
        self.store.bind_authorized_channel(
            owner_id="owner-a", channel="email", destination_ref="mailbox:verified",
            now=self.now,
        )
        self.store.set_enabled(owner_id="owner-a", channel="email", enabled=True, now=self.now)
        reopened = NotificationPreferenceStore(self.path)
        self.assertTrue(reopened.is_enabled(owner_id="owner-a", channel="email"))


if __name__ == "__main__":
    unittest.main()
