import unittest

from automation.agent_plan_monitor_service import (
    build_configured_supervisor,
    load_supervisor_factory,
)
from automation.agent_plan_monitor_supervisor import AgentPlanMonitorSupervisor


class AgentPlanMonitorServiceTests(unittest.TestCase):
    def test_factory_loader_accepts_operator_module_callable(self):
        factory = load_supervisor_factory(
            "automation.agent_plan_monitor_supervisor:AgentPlanMonitorSupervisor"
        )
        self.assertIs(factory, AgentPlanMonitorSupervisor)

    def test_factory_loader_rejects_executable_or_malformed_strings(self):
        for value in ("__import__('os'):system", "module", "module:callable;evil", ""):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    load_supervisor_factory(value)

    def test_configured_factory_must_return_monitor_supervisor(self):
        with self.assertRaises(TypeError):
            build_configured_supervisor(lambda: object())


if __name__ == "__main__":
    unittest.main()
