import unittest

from core.brain_status import build_brain_status


class BrainStatusTests(unittest.TestCase):
    def test_composed_core_reports_components_and_preserves_deny_all_policy(self):
        components = {
            "provider": object(),
            "skill_agent": object(),
            "task_agent": object(),
            "conversation_runtime": object(),
            "task_runtime": object(),
            "specialist_runtime": object(),
            "memory": object(),
            "searchable_memory": object(),
            "planner": object(),
            "knowledge_indexer": object(),
            "recovery_engine": object(),
            "stt": object(),
            "tts": object(),
            "wakeword": object(),
        }
        report = build_brain_status(
            components, voice_enabled=True, wakeword_configured=True,
            network_features_enabled=True,
        )
        self.assertEqual(report["status"], "composed")
        statuses = {item["key"]: item["status"] for item in report["components"]}
        self.assertEqual(statuses["conversation_runtime"], "composed")
        self.assertEqual(statuses["voice"], "configured")
        self.assertEqual(statuses["wakeword"], "manual")
        self.assertEqual(statuses["network_security"], "configured")
        self.assertEqual(report["tool_execution"], "deny_all")
        self.assertEqual(report["runtime_probe"], "not_performed")

    def test_missing_required_runtime_is_reported_as_degraded(self):
        report = build_brain_status({
            "provider": object(),
            "skill_agent": object(),
            "task_agent": object(),
            "conversation_runtime": None,
            "task_runtime": None,
            "memory": object(),
            "planner": object(),
        })
        statuses = {item["key"]: item["status"] for item in report["components"]}
        self.assertEqual(report["status"], "degraded")
        self.assertEqual(statuses["conversation_runtime"], "unavailable")
        self.assertEqual(statuses["task_runtime"], "unavailable")
        self.assertEqual(statuses["specialist_runtime"], "not_configured")
        self.assertEqual(statuses["voice"], "disabled")
        self.assertEqual(statuses["wakeword"], "disabled")
        self.assertEqual(statuses["network_security"], "disabled")

    def test_missing_optional_memory_does_not_degrade_essential_brain(self):
        report = build_brain_status({
            "provider": object(),
            "skill_agent": object(),
            "task_agent": object(),
            "conversation_runtime": object(),
            "task_runtime": object(),
            "memory": None,
            "planner": object(),
        })
        statuses = {item["key"]: item["status"] for item in report["components"]}
        self.assertEqual(report["status"], "composed")
        self.assertEqual(statuses["memory"], "not_configured")

    def test_task_plan_handlers_are_reported_only_when_composed(self):
        class Runtime:
            task_orchestrator = object()

        report = build_brain_status({"task_runtime": Runtime()})
        statuses = {item["key"]: item["status"] for item in report["components"]}
        self.assertEqual(statuses["task_plan_handlers"], "composed")
        self.assertEqual(report["status"], "degraded")


if __name__ == "__main__":
    unittest.main()
