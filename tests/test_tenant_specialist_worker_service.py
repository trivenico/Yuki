"""Tests for the operator-configured tenant worker service entry point."""
import unittest

from automation.tenant_specialist_worker_service import (
    build_configured_supervisor,
    load_supervisor_factory,
)
from automation.tenant_specialist_worker_supervisor import TenantSpecialistWorkerSupervisor


class TenantSpecialistWorkerServiceTests(unittest.TestCase):
    def test_factory_loader_accepts_operator_module_callable(self):
        factory = load_supervisor_factory(
            "automation.tenant_specialist_worker_supervisor:TenantSpecialistWorkerSupervisor"
        )
        self.assertIs(factory, TenantSpecialistWorkerSupervisor)

    def test_factory_loader_rejects_executable_or_malformed_strings(self):
        for value in ("__import__('os'):system", "module", "module:callable;evil", ""):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    load_supervisor_factory(value)

    def test_configured_factory_must_return_tenant_supervisor(self):
        with self.assertRaises(TypeError):
            build_configured_supervisor(lambda: object())


if __name__ == "__main__":
    unittest.main()
