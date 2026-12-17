import unittest

from api.production_service import load_production_app
from api.runtime import ConversationRuntime
from core.production_security_runtime import ProductionSecurityRuntime


class FakeApplication:
    store = object()

    def close(self):
        pass


class APIProductionServiceTests(unittest.TestCase):
    def test_systemd_unit_enforces_host_process_isolation(self):
        from pathlib import Path

        unit_path = Path(__file__).resolve().parents[1] / "deploy/systemd/yuki-api.service.example"
        unit = unit_path.read_text(encoding="utf-8")
        for directive in (
            "NoNewPrivileges=true",
            "ProtectSystem=strict",
            "ProtectHome=true",
            "ProtectKernelTunables=true",
            "ProtectKernelModules=true",
            "ProtectControlGroups=true",
            "ProtectClock=true",
            "ProtectHostname=true",
            "ProtectProc=invisible",
            "ProcSubset=pid",
            "RestrictNamespaces=true",
            "SystemCallArchitectures=native",
            "CapabilityBoundingSet=",
            "AmbientCapabilities=",
            "UMask=0077",
        ):
            with self.subTest(directive=directive):
                self.assertIn(directive, unit)
        for forbidden in ("Environment=YUKI_DATABASE_URL=", "Environment=DATABASE_URL=",
                          "Environment=YUKI_PROVIDER_TOKEN="):
            self.assertNotIn(forbidden, unit)

    def test_factory_must_be_callable(self):
        with self.assertRaisesRegex(TypeError, "api_bootstrap_factory_required"):
            load_production_app(None)

    def test_factory_must_return_conversation_runtime(self):
        with self.assertRaisesRegex(TypeError, "api_bootstrap_must_return_conversation_runtime"):
            load_production_app(lambda: object())

    def test_security_runtime_must_be_production_type(self):
        runtime = ConversationRuntime.__new__(ConversationRuntime)
        runtime.production_security_runtime = object()
        runtime.production_security = object()
        with self.assertRaisesRegex(TypeError, "api_runtime_must_own_production_security_runtime"):
            load_production_app(lambda: runtime)

    def test_context_must_be_the_runtime_owned_context(self):
        security_runtime = object.__new__(ProductionSecurityRuntime)
        security_runtime.security = object()
        security_runtime.verify_readiness = lambda: None
        app = ConversationRuntime(
            object(), FakeApplication(),
            production_security=object(),
            production_security_runtime=security_runtime,
        )
        app.production_security = object()
        with self.assertRaisesRegex(ValueError, "api_runtime_security_context_mismatch"):
            load_production_app(lambda: app)


    def test_readiness_failure_closes_transferred_runtime(self):
        closed = []
        security_runtime = object.__new__(ProductionSecurityRuntime)
        security_runtime.security = object()
        security_runtime.verify_readiness = lambda: (_ for _ in ()).throw(
            RuntimeError("security_not_ready")
        )
        security_runtime.close = lambda: closed.append("security")
        app = ConversationRuntime(
            object(), FakeApplication(),
            production_security=security_runtime.security,
            production_security_runtime=security_runtime,
        )
        with self.assertRaisesRegex(RuntimeError, "security_not_ready"):
            load_production_app(lambda: app)
        self.assertTrue(app._closed)
        self.assertEqual(closed, ["security"])

    def test_invalid_security_runtime_closes_transferred_runtime(self):
        closed = []
        class NotProductionRuntime:
            def __init__(self, security):
                self.security = security
            def verify_readiness(self):
                return None
            def close(self):
                closed.append("security")
        security_runtime = NotProductionRuntime(object())
        app = ConversationRuntime(
            object(), FakeApplication(),
            production_security=security_runtime.security,
            production_security_runtime=security_runtime,
        )
        with self.assertRaisesRegex(TypeError, "api_runtime_must_own_production_security_runtime"):
            load_production_app(lambda: app)
        self.assertTrue(app._closed)
        self.assertEqual(closed, ["security"])

    def test_valid_runtime_is_readiness_checked_before_return(self):
        calls = []
        security_runtime = object.__new__(ProductionSecurityRuntime)
        security_runtime.security = object()
        security_runtime.verify_readiness = lambda: calls.append("ready")
        app = ConversationRuntime(
            object(), FakeApplication(),
            production_security=security_runtime.security,
            production_security_runtime=security_runtime,
        )
        self.assertIs(load_production_app(lambda: app), app)
        self.assertEqual(calls, ["ready"])


if __name__ == "__main__":
    unittest.main()
