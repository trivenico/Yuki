import unittest

from core.brain_dependencies import build_brain_dependency_audit


class BrainDependencyAuditTests(unittest.TestCase):
    def _graph(self):
        provider = object()

        class Adapter:
            def __init__(self, value):
                self.provider = value

        class Loop:
            def __init__(self, value, protocol=None):
                self.model = Adapter(value)
                self.tool_protocol = protocol

        class Part:
            pass

        conversation = Part()
        conversation.conversations = Part()
        conversation.conversations.agent_loop = Loop(provider)
        conversation.memory_provider = Part()
        conversation.conversations.memory_for_owner = conversation.memory_provider

        task = Part()
        protocol = object()
        task.agent_loop = Loop(provider, protocol)
        task.tool_protocol = protocol
        task.dispatcher = Part()
        task.agent_handler = Part()
        task.agent_handler._dispatcher = task.dispatcher
        task.dispatcher._protocol = protocol
        task.task_store = Part()
        task.dispatcher._tasks = task.task_store
        task.worker = Part()
        task.worker._store = task.task_store
        task.agent_handler._store = task.task_store
        task.task_orchestrator = Part()
        task.agent_handler._task_orchestrator = task.task_orchestrator
        task.agent_handler._loop = task.agent_loop
        task.audit_log = Part()
        task.execution_ledger = Part()
        task.recovery = Part()
        task.recovery._audit = task.audit_log
        task.recovery._ledger = task.execution_ledger
        return provider, conversation, task

    def test_reports_shared_provider_and_task_dependency_edges(self):
        provider, conversation, task = self._graph()
        report = build_brain_dependency_audit(provider, conversation, task)
        self.assertEqual(report["status"], "connected")
        self.assertEqual(report["disconnected_count"], 0)
        self.assertEqual(report["tool_execution"], "deny_all")
        self.assertEqual(report["side_effects"], "none")

    def test_detects_provider_identity_mismatch(self):
        provider, conversation, task = self._graph()
        task.agent_loop.model.provider = object()
        report = build_brain_dependency_audit(provider, conversation, task)
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(report["status"], "degraded")
        self.assertEqual(statuses["task_provider"], "disconnected")


if __name__ == "__main__":
    unittest.main()
