import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import yuki
import yuki_learning
import yuki_tasks
import yuki_security
from providers import MockProvider
from yuki_agent import YukiAgent
from yuki_tools import TOOLS, calculate, run_tool
from yuki_security import SecurityPolicy, sanitize_text, write_audit_event
from yuki_providers import ProviderInfo, ProviderManager
from yuki import handle_command
from yuki_planner import create_plan, plan_summary
from yuki_events import EventBus
from yuki_approvals import ApprovalGate



class PlannerTests(unittest.TestCase):
    def test_plan_is_bounded_and_does_not_execute(self):
        plan = create_plan("Review repository", ["Inspect files", "Run tests"])
        summary = plan_summary(plan)
        self.assertIn("Plan is a proposal only", summary)
        self.assertEqual([step.status for step in plan.steps], ["pending", "pending"])

    def test_plan_rejects_too_many_steps(self):
        with self.assertRaises(ValueError):
            create_plan("Too large", [f"step {i}" for i in range(11)])


class EventBusTests(unittest.TestCase):
    def test_subscribe_publish_and_unsubscribe(self):
        bus = EventBus()
        received = []
        unsubscribe = bus.subscribe("task.started", received.append)
        self.assertEqual(bus.publish("task.started", {"id": "abc"}), 1)
        self.assertEqual(received, [{"id": "abc"}])
        unsubscribe()
        self.assertEqual(bus.publish("task.started", {"id": "def"}), 0)


class ApprovalTests(unittest.TestCase):
    def test_approval_gate_records_decision_without_execution(self):
        gate = ApprovalGate()
        request = gate.request("Publish release", "User requested a release")
        self.assertEqual(request.status, "pending")
        self.assertEqual(gate.decide(request.id, True),
                         f"Request {request.id} approved. No action was executed.")
        self.assertEqual(gate.decide(request.id, False), "Request already approved.")


class ProviderTests(unittest.TestCase):
    def test_mock_provider_echoes_prompt(self):
        self.assertIn("hello", MockProvider().generate("hello"))

    def test_agent_rejects_empty_prompt(self):
        self.assertEqual(YukiAgent().ask("   "), "Yuki: Please enter a message.")

    def test_agent_handles_provider_exception(self):
        class BrokenProvider:
            def is_available(self):
                raise RuntimeError("private provider details")
            def generate(self, prompt):
                raise AssertionError("should not be called")
        self.assertEqual(YukiAgent(BrokenProvider()).ask("hello"),
                         "Yuki: The provider encountered an error.")


class ProviderManagerTests(unittest.TestCase):
    def test_native_only_is_default_and_unimplemented_provider_is_rejected(self):
        manager = ProviderManager(environ={})
        self.assertIsNone(manager.current())
        self.assertIsNone(manager.create_selected_adapter())
        self.assertEqual(manager.select("openai"), "Selected provider: openai")
        result = manager.select("anthropic")
        self.assertIn("not implemented", result)
        self.assertEqual(manager.current().name, "openai")

    def test_selected_adapter_is_created_when_explicitly_configured(self):
        from providers.openai_compatible import OpenAICompatibleProvider
        manager = ProviderManager(environ={"YUKI_PROVIDER": "openai"})
        adapter = manager.create_selected_adapter()
        self.assertIsInstance(adapter, OpenAICompatibleProvider)
        self.assertFalse(adapter.is_available())

    def test_provider_selection_constructs_adapter_once_and_commits_atomically(self):
        manager = ProviderManager()
        created = []

        class FlakyProvider(MockProvider):
            pass

        def factory():
            if created:
                raise RuntimeError("factory must not be called twice")
            adapter = FlakyProvider()
            created.append(adapter)
            return adapter

        manager.register(ProviderInfo("flaky", ("test",), True), factory=factory)
        agent = YukiAgent(provider=manager.create_selected_adapter())
        result = handle_command("/provider select flaky", [], [], agent, manager,
                                SecurityPolicy(allowed_tools=TOOLS.keys()))

        self.assertEqual(result, "Selected provider: flaky")
        self.assertEqual(manager.current().name, "flaky")
        self.assertIs(agent.provider, created[0])
        self.assertIs(manager.create_selected_adapter(), created[0])

    def test_terminal_provider_selection_does_not_claim_unimplemented_provider(self):
        manager = ProviderManager()
        agent = YukiAgent(provider=manager.create_selected_adapter())
        result = handle_command("/provider select anthropic", [], [], agent, manager,
                                SecurityPolicy(allowed_tools=TOOLS.keys()))
        self.assertIn("not implemented", result)
        self.assertIsNone(agent.provider)

    def test_dashboard_reports_core_status(self):
        manager = ProviderManager()
        agent = YukiAgent(provider=manager.create_selected_adapter())
        result = handle_command("/dashboard", [], [], agent, manager,
                                SecurityPolicy(allowed_tools=TOOLS.keys()))
        self.assertIn("Yuki dashboard", result)
        self.assertIn("Provider: none", result)
        self.assertIn("Yuki native core is ready", result)


class ToolTests(unittest.TestCase):
    def test_calculator_handles_arithmetic(self):
        self.assertEqual(calculate("12 * (3 + 4)"), "84")

    def test_calculator_rejects_code(self):
        self.assertIn("Could not calculate", calculate("__import__('os').system('echo unsafe')"))

    def test_calculator_rejects_boolean(self):
        self.assertIn("Could not calculate", calculate("True + 1"))

    def test_unknown_tool_is_rejected(self):
        self.assertIn("Unknown tool", run_tool("shell", "whoami"))


class SecurityTests(unittest.TestCase):
    def test_sanitizer_redacts_credentials(self):
        self.assertNotIn("supersecretvalue123", sanitize_text("api_key=supersecretvalue123"))
        self.assertIn("[REDACTED]", sanitize_text("api_key=supersecretvalue123"))

    def test_empty_policy_denies_every_tool(self):
        policy = SecurityPolicy(allowed_tools=[])
        self.assertEqual(policy.allowed_tools(), [])
        self.assertFalse(policy.authorize_tool("calculate"))

    def test_policy_defaults_to_allow_list(self):
        policy = SecurityPolicy(allowed_tools=TOOLS.keys())
        self.assertTrue(policy.authorize_tool("calculate"))
        self.assertFalse(policy.authorize_tool("shell"))
        self.assertFalse(policy.authorize_tool("../calculate"))

    def test_audit_log_stores_metadata_only_and_is_bounded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "audit.json"
            with patch.object(yuki_security, "AUDIT_FILE", path):
                self.assertTrue(write_audit_event("tool:calculate", "completed"))
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data[0]["action"], "tool:calculate")
                self.assertNotIn("argument", data[0])
                self.assertNotIn("secret", data[0])

    def test_corrupt_audit_log_blocks_writes_without_overwriting_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "audit.json"
            corrupt = '{"previous":"audit evidence"'
            path.write_text(corrupt, encoding="utf-8")
            with patch.object(yuki_security, "AUDIT_FILE", path):
                self.assertFalse(write_audit_event("tool:calculate", "completed"))
                with self.assertRaisesRegex(RuntimeError, "no data was overwritten"):
                    yuki_security.load_audit_events()
            self.assertEqual(path.read_text(encoding="utf-8"), corrupt)

    def test_invalid_audit_root_blocks_writes_without_overwriting_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "audit.json"
            invalid = '{"not":"an audit list"}'
            path.write_text(invalid, encoding="utf-8")
            with patch.object(yuki_security, "AUDIT_FILE", path):
                self.assertFalse(write_audit_event("tool:calculate", "completed"))
                with self.assertRaisesRegex(RuntimeError, "no data was overwritten"):
                    yuki_security.load_audit_events()
            self.assertEqual(path.read_text(encoding="utf-8"), invalid)

    def test_missing_audit_log_is_valid_first_use_state(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "audit.json"
            with patch.object(yuki_security, "AUDIT_FILE", path):
                self.assertEqual(yuki_security.load_audit_events(), [])
                self.assertTrue(write_audit_event("tool:calculate", "completed"))
                self.assertEqual(len(yuki_security.load_audit_events()), 1)


class MemoryStoreTests(unittest.TestCase):
    def test_missing_memory_store_is_valid_first_use_state(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memory.json"
            with patch.object(yuki, "MEMORY_FILE", path):
                self.assertEqual(yuki.load_memory(), [])
                self.assertEqual(yuki.add_memory_note("first note"), (True, ["first note"]))
                self.assertEqual(yuki.load_memory(), ["first note"])

    def test_corrupt_memory_store_blocks_updates_without_overwriting_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memory.json"
            corrupt = '{"prior":"memory evidence"'
            path.write_text(corrupt, encoding="utf-8")
            with patch.object(yuki, "MEMORY_FILE", path):
                with self.assertRaisesRegex(RuntimeError, "existing data was not changed"):
                    yuki.load_memory()
                self.assertEqual(yuki.add_memory_note("new note"), (False, []))
                self.assertFalse(yuki.clear_memory_store())
                self.assertFalse(yuki.save_memory(["replacement"]))
            self.assertEqual(path.read_text(encoding="utf-8"), corrupt)

    def test_invalid_memory_structure_blocks_updates(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memory.json"
            invalid = '{"not":"a list"}'
            path.write_text(invalid, encoding="utf-8")
            with patch.object(yuki, "MEMORY_FILE", path):
                self.assertEqual(yuki.add_memory_note("new note"), (False, []))
                self.assertFalse(yuki.clear_memory_store())
            self.assertEqual(path.read_text(encoding="utf-8"), invalid)

    def test_concurrent_memory_additions_are_not_lost(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memory.json"
            with patch.object(yuki, "MEMORY_FILE", path):
                with ThreadPoolExecutor(max_workers=8) as pool:
                    results = list(pool.map(
                        yuki.add_memory_note,
                        [f"note-{index}" for index in range(40)],
                    ))
                self.assertTrue(all(saved for saved, _ in results))
                memory = yuki.load_memory()
                self.assertEqual(len(memory), 40)
                self.assertEqual(set(memory), {f"note-{index}" for index in range(40)})


class TaskTests(unittest.TestCase):
    def test_tasks_persist_and_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tasks.json"
            with patch.object(yuki_tasks, "TASKS_FILE", path):
                tasks = []
                self.assertEqual(yuki_tasks.add_task(tasks, "Test task"), "Task added.")
                self.assertEqual(yuki_tasks.complete_task(tasks, 1), "Task completed.")
                self.assertTrue(yuki_tasks.load_tasks()[0]["completed"])

    def test_corrupt_task_file_fails_closed_without_overwriting_data(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tasks.json"
            corrupt = "{broken"
            path.write_text(corrupt, encoding="utf-8")
            with patch.object(yuki_tasks, "TASKS_FILE", path):
                with self.assertRaisesRegex(RuntimeError, "no data was overwritten"):
                    yuki_tasks.load_tasks()
            self.assertEqual(path.read_text(encoding="utf-8"), corrupt)


class LearningTests(unittest.TestCase):
    def test_outcome_is_saved_and_matching_lesson_found(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "learning.json"
            with patch.object(yuki_learning, "HISTORY_FILE", path):
                result = yuki_learning.record_outcome(
                    "Organize project files", "success",
                    "Group files by type", "Group related files before reviewing them"
                )
                self.assertIn("recorded", result.lower())
                self.assertTrue(yuki_learning.suggest_lessons("Organize project files"))

    def test_learning_redacts_key_like_text(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "learning.json"
            with patch.object(yuki_learning, "HISTORY_FILE", path):
                yuki_learning.record_outcome("test", "api_key=supersecretvalue123")
                saved = path.read_text(encoding="utf-8")
                self.assertNotIn("supersecretvalue123", saved)
                self.assertIn("[REDACTED]", saved)


    def test_dashboard_uses_real_line_breaks(self):
        manager = ProviderManager()
        agent = YukiAgent(provider=manager.create_selected_adapter())
        result = handle_command("/dashboard", [], [], agent, manager,
                                SecurityPolicy(allowed_tools=TOOLS.keys()))
        self.assertIn("\nProvider: none (", result)
        self.assertNotIn("\\nProvider: none (", result)

    def test_skill_list_uses_real_line_breaks(self):
        manager = ProviderManager()
        agent = YukiAgent(provider=manager.create_selected_adapter())
        with tempfile.TemporaryDirectory() as folder:
            approval_db = Path(folder) / ".yuki" / "skill_approvals.sqlite3"
            with patch("yuki._SKILL_APPROVAL_DB", approval_db):
                with patch("yuki.SkillRegistry.defaults") as defaults:
                    registry = defaults.return_value
                    registry.describe.return_value = [
                        {"name": "first", "risk": "low", "description": "first skill"},
                        {"name": "second", "risk": "low", "description": "second skill"},
                    ]
                    result = handle_command("/skill list", [], [], agent, manager,
                                            SecurityPolicy(allowed_tools=TOOLS.keys()))
        self.assertIn("\nsecond [low]", result)
        self.assertNotIn("\\nsecond [low]", result)



if __name__ == "__main__":
    unittest.main()
