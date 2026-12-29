
"""Versioned lifecycle tests for proactive alerts."""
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

    def _alert(self):
        return self.store.observe(
            owner_id="owner-a", category="task.failed", subject="task-1",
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

    def test_owner_isolation_stale_version_and_terminal_state(self):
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

    def test_legacy_alert_rows_migrate_and_repeated_observation_does_not_reopen(self):
        alert_id = self._alert()["fingerprint"]
        self.store.resolve(
            owner_id="owner-a", alert_id=alert_id, actor_id="owner-a",
            expected_version=1,
        )
        self._alert()
        reopened = ProactiveAlertStore(Path(self.tempdir.name) / "alerts.sqlite3")
        row = reopened.recent(owner_id="owner-a")[0]
        self.assertEqual(row["alert_id"], alert_id)
        self.assertEqual(row["status"], "resolved")
        self.assertEqual(row["version"], 2)


if __name__ == "__main__":
    unittest.main()
