import unittest
import tempfile
from pathlib import Path

from core.resilience import ResilienceMonitor
from core.self_healing import SelfHealingEngine
from core.recovery_audit import RecoveryAuditLog


class ResilienceMonitorTests(unittest.TestCase):
    def test_healthy_check(self):
        report = ResilienceMonitor([("ready", lambda: True)]).run()
        self.assertEqual(report.status, "healthy")
        self.assertEqual(report.checks[0].status, "healthy")

    def test_false_check_is_unhealthy(self):
        report = ResilienceMonitor([("ready", lambda: False)]).run()
        self.assertEqual(report.status, "unhealthy")

    def test_exception_is_sanitized(self):
        def broken():
            raise RuntimeError("secret-token")
        report = ResilienceMonitor([("broken", broken)]).run()
        self.assertEqual(report.status, "error")
        self.assertNotIn("secret-token", report.checks[0].detail)

    def test_duplicate_names_rejected(self):
        monitor = ResilienceMonitor([("ready", lambda: True)])
        with self.assertRaises(ValueError):
            monitor.register("ready", lambda: True)


class SelfHealingTests(unittest.TestCase):
    def test_missing_approval_provider_fails_closed(self):
        calls = []
        engine = SelfHealingEngine()
        engine.register("restart_demo", lambda: calls.append("ran") or True)
        result = engine.execute_approved(engine.propose("restart_demo", "test"))
        self.assertEqual(result.status, "approval_required")
        self.assertEqual(calls, [])

    def test_denial_does_not_execute(self):
        calls = []
        engine = SelfHealingEngine(lambda proposal: False)
        engine.register("restart_demo", lambda: calls.append("ran") or True)
        result = engine.execute_approved(engine.propose("restart_demo", "test"))
        self.assertEqual(result.status, "denied")
        self.assertEqual(calls, [])

    def test_approval_executes_registered_action(self):
        calls = []
        engine = SelfHealingEngine(lambda proposal: True)
        engine.register("recover", lambda: calls.append("ran") or True, risk="low")
        result = engine.execute_approved(engine.propose("recover", "approved test"))
        self.assertTrue(result.ok)
        self.assertEqual(calls, ["ran"])


    def test_unapproved_recovery_does_not_execute(self):
        calls = []
        engine = SelfHealingEngine(lambda proposal: False)
        engine.register("safe_probe", lambda: calls.append("ran") or {"ok": True}, risk="low")
        result = engine.execute_approved(engine.propose("safe_probe", "verify readiness"))
        self.assertEqual(result.status, "denied")
        self.assertEqual(calls, [])

    def test_recovery_callback_failure_is_sanitized(self):
        def broken():
            raise RuntimeError("private-path-or-secret")
        engine = SelfHealingEngine(lambda proposal: True)
        engine.register("broken_probe", broken, risk="low")
        result = engine.execute_approved(engine.propose("broken_probe", "test failure"))
        self.assertEqual(result.status, "failed")
        self.assertNotIn("private-path-or-secret", result.message)

    def test_unknown_action_rejected(self):
        engine = SelfHealingEngine(lambda proposal: True)
        with self.assertRaises(KeyError):
            engine.propose("unknown", "test")





class RecoveryAuditLogTests(unittest.TestCase):
    def test_records_only_bounded_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            log = RecoveryAuditLog(Path(directory) / "recovery.sqlite3", max_events=100)
            log.record("readiness_refresh", "completed")
            events = log.recent()
            self.assertEqual(events[0]["action"], "readiness_refresh")
            self.assertEqual(events[0]["status"], "completed")

    def test_invalid_status_is_normalized(self):
        with tempfile.TemporaryDirectory() as directory:
            log = RecoveryAuditLog(Path(directory) / "recovery.sqlite3", max_events=100)
            log.record("probe", "secret payload")
            self.assertEqual(log.recent()[0]["status"], "invalid")

    def test_recent_limit_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            log = RecoveryAuditLog(Path(directory) / "recovery.sqlite3", max_events=100)
            with self.assertRaises(ValueError):
                log.recent(201)

    def test_max_events_configuration_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "recovery.sqlite3"
            for invalid_limit in (99, 100001, True):
                with self.assertRaises(ValueError):
                    RecoveryAuditLog(path, max_events=invalid_limit)


class RuntimeHealthIntegrationTests(unittest.TestCase):
    def test_health_monitor_checks_are_explicit_and_read_only(self):
        from pathlib import Path
        from core.readiness import build_readiness_report

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            calls = []
            monitor = ResilienceMonitor([
                ("workspace_directory", lambda: workspace.is_dir()),
                ("agent_skill_interface", lambda: callable(getattr(type("Agent", (), {"run_skill": lambda self: None})(), "run_skill", None))),
                ("readiness_report", lambda: isinstance(build_readiness_report(
                    environ={}, executable_finder=lambda name: None, module_finder=lambda name: None
                ).to_dict().get("capabilities"), dict)),
            ])
            report = monitor.run()
            self.assertEqual(report.status, "healthy")
            self.assertEqual(len(report.checks), 3)
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()


    def test_recovery_persists_intent_before_execution_and_result_afterward(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = RecoveryAuditLog(Path(directory) / "recovery.sqlite3")
            calls = []
            engine = SelfHealingEngine(
                lambda proposal: True,
                audit_log=audit,
            )
            engine.register("restart_demo", lambda: calls.append("ran") or True, risk="low")
            result = engine.execute_approved(
                engine.propose("restart_demo", "recover service")
            )
            self.assertEqual(result.status, "completed")
            self.assertEqual(calls, ["ran"])
            events = audit.recent()
            self.assertEqual([event["status"] for event in events], ["completed", "started"])

    def test_audit_failure_fails_closed_before_recovery_callback(self):
        class BrokenAudit:
            def record(self, action, status):
                raise OSError("audit store unavailable")

        calls = []
        engine = SelfHealingEngine(lambda proposal: True, audit_log=BrokenAudit())
        engine.register("restart_demo", lambda: calls.append("ran") or True, risk="low")
        result = engine.execute_approved(
            engine.propose("restart_demo", "recover service")
        )
        self.assertEqual(result.status, "audit_error")
        self.assertEqual(calls, [])
