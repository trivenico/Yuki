import tempfile
import unittest

from automation.specialist_catalog import (
    build_specialist_agents,
    build_specialist_handlers,
    specialist_catalog,
    SpecialistIntentPlanner,
)
from automation.local_worker_runtime import build_local_worker_runtime
from core.planner import Planner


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

    def test_brain_goal_routes_to_specific_specialist_and_falls_back_safely(self):
        planner = SpecialistIntentPlanner(Planner(max_steps=5))
        market_tasks = planner.decompose("Research the market size")
        market = next(task for task in market_tasks if task.task_id == "research")
        self.assertEqual(market.required_capabilities, ("market_research",))

        backend_tasks = planner.decompose("Build a backend API")
        implementation = next(task for task in backend_tasks if task.task_id == "implementation")
        self.assertEqual(implementation.required_capabilities, ("backend_engineering",))

        broad_tasks = planner.decompose("Help me think through an unfamiliar request")
        self.assertEqual(broad_tasks[0].required_capabilities, ("research",))

        agent_by_capability = {
            capability: agent
            for agent in build_specialist_agents()
            for capability in agent.capabilities
        }
        self.assertEqual(agent_by_capability["market_research"].agent_id, "yuki_market_research")
        self.assertEqual(agent_by_capability["backend_engineering"].agent_id, "yuki_backend_engineering")

    def test_additional_specialist_intents_resolve_to_catalog_profiles(self):
        planner = SpecialistIntentPlanner(Planner(max_steps=5))
        cases = (
            ("Analyze industry trends", "research", "industry_analysis"),
            ("Research sustainability impacts", "research", "sustainability_research"),
            ("Assess geopolitical risks", "research", "geopolitical_research"),
            ("Map the process workflow", "research", "process_analysis"),
            ("Define product requirements", "research", "product_research"),
            ("Define acceptance criteria", "research", "requirements_analysis"),
            ("Build an LLM integration", "implementation", "ai_engineering"),
            ("Prepare workforce planning", "summary", "people_operations"),
        )
        for goal, task_id, capability in cases:
            with self.subTest(goal=goal):
                tasks = planner.decompose(goal)
                task = next(item for item in tasks if item.task_id == task_id)
                self.assertEqual(task.required_capabilities, (capability,))

    def test_intent_routing_requires_word_boundaries(self):
        planner = SpecialistIntentPlanner(Planner(max_steps=5))

        rapid = planner.decompose("Build a rapid deployment system")
        rapid_task = next(task for task in rapid if task.task_id == "implementation")
        self.assertEqual(rapid_task.required_capabilities, ("coding",))

        api = planner.decompose("Build an API endpoint")
        api_task = next(task for task in api if task.task_id == "implementation")
        self.assertEqual(api_task.required_capabilities, ("api_engineering",))

        ml = planner.decompose("Build an ML inference pipeline")
        ml_task = next(task for task in ml if task.task_id == "implementation")
        self.assertEqual(ml_task.required_capabilities, ("ml_engineering",))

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
