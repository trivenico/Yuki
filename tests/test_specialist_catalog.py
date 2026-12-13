import tempfile
import unittest

from automation.specialist_catalog import (
    build_specialist_agents,
    build_specialist_handlers,
    specialist_catalog,
)
from automation.local_worker_runtime import build_local_worker_runtime


class SpecialistCatalogTests(unittest.TestCase):
    def test_catalog_has_100_unique_profiles_across_four_families(self):
        catalog = specialist_catalog()
        self.assertEqual(len(catalog), 100)
        self.assertEqual(len({item.agent_id for item in catalog}), 100)
        self.assertEqual(len({item.capability for item in catalog}), 100)
        self.assertEqual(
            {item.family for item in catalog},
            {"research", "coding", "testing", "reporting"},
        )
        self.assertEqual(
            {family: sum(item.family == family for item in catalog)
             for family in ("research", "coding", "testing", "reporting")},
            {"research": 25, "coding": 25, "testing": 25, "reporting": 25},
        )

    def test_coordinator_definitions_are_valid_and_unique(self):
        agents = build_specialist_agents()
        self.assertEqual(len(agents), 100)
        self.assertEqual(len({agent.agent_id for agent in agents}), 100)
        for agent in agents:
            self.assertEqual(agent.action, "emit")
            self.assertEqual(len(agent.capabilities), 1)

    def test_handlers_apply_profile_focus_and_delegate_to_safe_family(self):
        calls = []
        role_handlers = {
            role: (lambda request, _role=role: calls.append((_role, request)) or _role)
            for role in ("research", "coding", "testing", "reporting")
        }
        handlers = build_specialist_handlers(role_handlers)
        self.assertEqual(len(handlers), 100)
        result = handlers["yuki_market_research"]("Estimate the target market")
        self.assertEqual(result, "research")
        self.assertEqual(calls[0][0], "research")
        self.assertIn("Specialist focus: Market sizing", calls[0][1])
        self.assertIn("Estimate the target market", calls[0][1])

    def test_local_worker_registers_catalog_without_starting_workers(self):
        class Provider:
            def is_available(self):
                return True

            def generate(self, prompt):
                return "bounded result"

        with tempfile.TemporaryDirectory() as directory:
            local = build_local_worker_runtime(directory, provider=Provider())
        self.assertEqual(len(local.coordinator.agents), 104)
        self.assertEqual(len(local.supervisor.worker.handlers), 104)
        self.assertEqual(local.supervisor.max_tasks_per_cycle, 3)


if __name__ == "__main__":
    unittest.main()
