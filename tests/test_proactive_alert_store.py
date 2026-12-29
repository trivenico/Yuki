"""Lifecycle and migration tests for proactive alert persistence."""
import tempfile
import unittest
from pathlib import Path

from core.proactive_alerts import ProactiveAlertStore


class ProactiveAlertLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = ProactiveAlertStore(Path(self.tempdir.name) / "alerts.sqlite3")

    def tearDown(self):
        self.tempdir.cleanup()

    def _alert(self, owner="owner-a", subject="task-1"):
        return self.store.observe(
            owner_id=owner, category="task.failed", subject=subject,
            message="Task needs review.", notifications_enabled=False,
        )

    def test_acknowledge_resolve_and_audit_are_version_fenced(self):
        alert_id = self._alert()["fingerprint"]
        acknowledged = self.store.acknowledge(
            owner_id="owner-a", alert_id=alert_id, actor_id="owner-a",
            expected_version=1,
        )
        self.assertEqual((acknowledged["status"], acknowledged["version"]), ("acknowledged", 2))
        resolved = self.store.resolve(
            owner_id="owner-a", alert_id=alert_id, actor_id="owner-a",
            expected_version=2,
        )
        self.assertEqual((resolved["status"], resolved["version"]), ("resolved", 3))
        row = self.store.recent(owner_id="owner-a")[0]
        self.assertEqual((row["alert_id"], row["status"], row["version"]), (alert_id, "resolved", 3))
        audit = self.store.audit_history(owner_id="owner-a", alert_id=alert_id)
        self.assertEqual([entry["action"] for entry in reversed(audit)], ["acknowledged", "resolved"])
        self.assertTrue(all(entry["actor_id"] == "owner-a" for entry in audit))

    def test_transitions_reject_other_owner_stale_versions_and_terminal_reopen(self):
        alert_id = self._alert()["fingerprint"]
        with self.assertRaises(KeyError):
            self.store.acknowledge(
                owner_id="owner-b", alert_id=alert_id, actor_id="owner-b",
                expected_version=1,
            )
        self.store.acknowledge(
            owner_id="owner-a", alert_id=alert_id, actor_id="owner-a",
            expected_version=1,
        )
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            self.store.resolve(
                owner_id="owner-a", alert_id=alert_id, actor_id="owner-a",
                expected_version=1,
            )
        self.store.resolve(
            owner_id="owner-a", alert_id=alert_id, actor_id="owner-a",
            expected_version=2,
        )
        with self.assertRaisesRegex(ValueError, "invalid_alert_transition"):
            self.store.acknowledge(
                owner_id="owner-a", alert_id=alert_id, actor_id="owner-a",
                expected_version=3,
            )

    def test_existing_rows_migrate_to_active_version_one(self):
        alert_id = self._alert()["fingerprint"]
        migrated = ProactiveAlertStore(Path(self.tempdir.name) / "alerts.sqlite3")
        row = migrated.recent(owner_id="owner-a")[0]
        self.assertEqual(row["alert_id"], alert_id)
        self.assertEqual(row["status"], "active")
        self.assertEqual(row["version"], 1)
        self.assertIsNone(row["acknowledged_at"])
        self.assertIsNone(row["resolved_at"])

    def test_repeated_observation_does_not_reopen_resolved_alert(self):
        alert_id = self._alert()["fingerprint"]
        self.store.resolve(
            owner_id="owner-a", alert_id=alert_id, actor_id="owner-a",
            expected_version=1,
        )
        self._alert()
        row = self.store.recent(owner_id="owner-a")[0]
        self.assertEqual(row["status"], "resolved")
        self.assertEqual(row["version"], 2)


if __name__ == "__main__":
    unittest.main()
