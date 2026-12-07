import tempfile
import unittest
from pathlib import Path

from core.operational_intelligence import OperationalIntelligence
from core.recovery_audit import RecoveryAuditLog
from core.resilience import ResilienceMonitor
from core.self_healing import SelfHealingEngine


class OperationalIntelligenceTests(unittest.TestCase):
    def test_assessment_recommends_only_explicitly_mapped_recovery(self):
        calls = []
        monitor = ResilienceMonitor([
            ("provider_ready", lambda: False),
            ("database_ready", lambda: False),
            ("worker_ready", lambda: True),
        ])
        recovery = SelfHealingEngine(lambda proposal: True)
        recovery.register("refresh_provider", lambda: calls.append("executed") or True, risk="low")
        assessment = OperationalIntelligence(
            monitor, recovery, {"provider_ready": "refresh_provider"}
        ).assess()

        self.assertEqual([item.action for item in assessment.recommendations], ["refresh_provider"])
        self.assertEqual(assessment.unmapped_failures, ("database_ready",))
        self.assertEqual(calls, [])
        self.assertEqual(assessment.health.status, "unhealthy")

    def test_unknown_configured_action_is_reported_as_unmapped(self):
        monitor = ResilienceMonitor([("provider_ready", lambda: False)])
        recovery = SelfHealingEngine()
        assessment = OperationalIntelligence(
            monitor, recovery, {"provider_ready": "missing_action"}
        ).assess()
        self.assertEqual(assessment.recommendations, ())
        self.assertEqual(assessment.unmapped_failures, ("provider_ready",))

    def test_assessment_includes_bounded_recovery_history(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = RecoveryAuditLog(Path(directory) / "audit.sqlite3")
            audit.record("refresh_provider", "completed")
            assessment = OperationalIntelligence(
                ResilienceMonitor([("provider_ready", lambda: True)]),
                SelfHealingEngine(),
                {},
                audit_log=audit,
                history_limit=5,
            ).assess()
        self.assertEqual(assessment.audit_status, "available")
        self.assertEqual(assessment.recent_recovery_events[0]["status"], "completed")

    def test_audit_failure_does_not_break_health_assessment(self):
        class BrokenAudit:
            def recent(self, limit):
                raise OSError("private storage path")

        assessment = OperationalIntelligence(
            ResilienceMonitor([("ready", lambda: True)]),
            SelfHealingEngine(),
            {},
            audit_log=BrokenAudit(),
        ).assess()
        self.assertEqual(assessment.health.status, "healthy")
        self.assertEqual(assessment.audit_status, "unavailable")
        self.assertEqual(assessment.recent_recovery_events, ())

    def test_invalid_history_limit_rejected(self):
        with self.assertRaises(ValueError):
            OperationalIntelligence(ResilienceMonitor(), SelfHealingEngine(), {}, history_limit=0)


if __name__ == "__main__":
    unittest.main()
