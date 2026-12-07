import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.incident_intelligence import IncidentIntelligenceStore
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


    def test_execute_and_verify_confirms_health_recovers(self):
        state = {"ready": False}
        calls = []
        monitor = ResilienceMonitor([("provider_ready", lambda: state["ready"])])
        recovery = SelfHealingEngine(lambda proposal: True)
        def restore():
            calls.append("restored")
            state["ready"] = True
            return True
        recovery.register("refresh_provider", restore, risk="low")
        coordinator = OperationalIntelligence(monitor, recovery, {"provider_ready": "refresh_provider"})
        proposal = coordinator.assess().recommendations[0]
        result = coordinator.execute_and_verify(proposal)
        self.assertTrue(result.verified)
        self.assertEqual(result.verification_status, "verified")
        self.assertEqual(result.health.status, "healthy")
        self.assertEqual(calls, ["restored"])

    def test_execution_does_not_verify_when_approval_is_denied(self):
        calls = []
        monitor = ResilienceMonitor([("provider_ready", lambda: False)])
        recovery = SelfHealingEngine(lambda proposal: False)
        recovery.register("refresh_provider", lambda: calls.append("ran") or True, risk="low")
        coordinator = OperationalIntelligence(monitor, recovery, {"provider_ready": "refresh_provider"})
        result = coordinator.execute_and_verify(coordinator.assess().recommendations[0])
        self.assertEqual(result.recovery.status, "denied")
        self.assertEqual(result.verification_status, "not_run")
        self.assertIsNone(result.health)
        self.assertEqual(calls, [])

    def test_callback_success_without_health_recovery_is_not_verified(self):
        monitor = ResilienceMonitor([("provider_ready", lambda: False)])
        recovery = SelfHealingEngine(lambda proposal: True)
        recovery.register("refresh_provider", lambda: True, risk="low")
        coordinator = OperationalIntelligence(monitor, recovery, {"provider_ready": "refresh_provider"})
        result = coordinator.execute_and_verify(coordinator.assess().recommendations[0])
        self.assertEqual(result.recovery.status, "completed")
        self.assertEqual(result.verification_status, "verification_failed")
        self.assertFalse(result.verified)

    def test_ambiguous_action_mapping_blocks_execution(self):
        calls = []
        monitor = ResilienceMonitor([("provider_a", lambda: False), ("provider_b", lambda: False)])
        recovery = SelfHealingEngine(lambda proposal: True)
        recovery.register("restart_shared", lambda: calls.append("ran") or True)
        coordinator = OperationalIntelligence(
            monitor, recovery, {"provider_a": "restart_shared", "provider_b": "restart_shared"}
        )
        result = coordinator.execute_and_verify(recovery.propose("restart_shared", "test"))
        self.assertEqual(result.recovery.status, "blocked")
        self.assertEqual(calls, [])


    def test_assessment_records_and_surfaces_recurring_incidents(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3")
            state = {"ready": False}
            coordinator = OperationalIntelligence(
                ResilienceMonitor([("provider_ready", lambda: state["ready"])]),
                SelfHealingEngine(),
                {},
                incident_store=store,
            )
            first = coordinator.assess()
            second = coordinator.assess()
            self.assertEqual(first.incident_status, "available")
            self.assertEqual(second.recent_incidents[0]["occurrence_count"], 2)
            self.assertTrue(second.recent_incidents[0]["active"])
            state["ready"] = True
            resolved = coordinator.assess()
            self.assertFalse(resolved.recent_incidents[0]["active"])
            self.assertEqual(resolved.recent_incidents[0]["resolution_count"], 1)

    def test_incident_store_failure_does_not_break_health_assessment(self):
        class BrokenIncidentStore:
            def observe(self, report):
                raise OSError("private database location")
            def recent(self, limit):
                return []

        assessment = OperationalIntelligence(
            ResilienceMonitor([("ready", lambda: True)]),
            SelfHealingEngine(),
            {},
            incident_store=BrokenIncidentStore(),
        ).assess()
        self.assertEqual(assessment.health.status, "healthy")
        self.assertEqual(assessment.incident_status, "unavailable")
        self.assertEqual(assessment.recent_incidents, ())


    def test_assessment_surfaces_verified_recovery_effectiveness(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = RecoveryAuditLog(Path(directory) / "audit.sqlite3")
            audit.record("refresh_provider", "completed")
            audit.record("refresh_provider", "verified")
            audit.record("restart_provider", "verification_failed")
            assessment = OperationalIntelligence(
                ResilienceMonitor([("ready", lambda: True)]),
                SelfHealingEngine(),
                {},
                audit_log=audit,
            ).assess()
        insights = {item["action"]: item for item in assessment.recovery_insights}
        self.assertEqual(insights["refresh_provider"]["verified_successes"], 1)
        self.assertEqual(insights["refresh_provider"]["unverified_completions"], 1)
        self.assertEqual(insights["restart_provider"]["verification_failures"], 1)


    def test_assessment_surfaces_increasing_operational_risk(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3")
            now = datetime.now(timezone.utc)
            for index in range(4):
                store.observe(
                    ResilienceMonitor([("provider_ready", lambda: False)]).run(),
                    observed_at=now - timedelta(minutes=90, seconds=index),
                )
            for index in range(6):
                store.observe(
                    ResilienceMonitor([("provider_ready", lambda: False)]).run(),
                    observed_at=now - timedelta(minutes=30, seconds=index),
                )
            assessment = OperationalIntelligence(
                ResilienceMonitor([("provider_ready", lambda: False)]),
                SelfHealingEngine(),
                {},
                incident_store=store,
            ).assess()
        risk, = assessment.operational_risks
        self.assertEqual(risk["check_name"], "provider_ready")
        self.assertEqual(risk["risk"], "high")
        self.assertEqual(risk["current_window_failures"], 7)
        self.assertEqual(risk["previous_window_failures"], 4)


    def test_assessment_surfaces_dependency_root_cause_candidates(self):
        monitor = ResilienceMonitor([
            ("database", lambda: False),
            ("api", lambda: False),
            ("worker", lambda: False),
            ("cache", lambda: True),
        ])
        assessment = OperationalIntelligence(
            monitor,
            SelfHealingEngine(),
            {},
            dependency_graph={
                "database": ["api", "worker"],
                "cache": ["api", "worker"],
            },
        ).assess()
        candidates = {
            item["dependency"]: item for item in assessment.root_cause_candidates
        }
        candidate = candidates["database"]
        self.assertEqual(candidate["confidence"], "high")
        self.assertEqual(candidate["affected_checks"], ["api", "worker"])
        self.assertEqual(candidates["cache"]["confidence"], "low")
        self.assertIn("root_cause_candidates", assessment.to_dict())


    def test_dependency_graph_rejects_unbounded_or_invalid_entries(self):
        monitor = ResilienceMonitor([("ready", lambda: True)])
        with self.assertRaises(TypeError):
            OperationalIntelligence(monitor, SelfHealingEngine(), {}, dependency_graph=[])
        with self.assertRaises(ValueError):
            OperationalIntelligence(
                monitor, SelfHealingEngine(), {},
                dependency_graph={"database": ["api", ""]},
            )

    def test_assessment_has_empty_root_cause_candidates_without_graph(self):
        assessment = OperationalIntelligence(
            ResilienceMonitor([("ready", lambda: True)]),
            SelfHealingEngine(),
            {},
        ).assess()
        self.assertEqual(assessment.root_cause_candidates, ())
        self.assertEqual(assessment.to_dict()["root_cause_candidates"], [])


if __name__ == "__main__":
    unittest.main()
