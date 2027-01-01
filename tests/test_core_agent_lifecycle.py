import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from core.agent import YukiCoreAgent
from skills.file_skill import FileSkill, SECURE_DESCRIPTOR_ACCESS
from skills.registry import SkillRegistry


class YukiCoreAgentLifecycleTests(unittest.TestCase):
    def test_agent_close_releases_registry_and_clears_pending_approvals(self):
        skill = Mock()
        skill.name = "files"
        skill.description = "workspace listing"
        skill.risk = "low"
        skill.execute.return_value = None
        registry = SkillRegistry((skill,))
        agent = YukiCoreAgent(registry=registry)
        agent.invocation_approvals.approve("files", "workspace")
        agent.close()
        self.assertTrue(agent.closed)
        self.assertTrue(registry.closed)
        self.assertIsNone(registry.get("files"))
        self.assertEqual(registry.names(), ())
        self.assertEqual(registry.describe(), [])
        self.assertEqual(registry.trusted_builtin_instances, {})
        self.assertFalse(agent.invocation_approvals.consume("files", "workspace"))
        skill.close.assert_called_once_with()

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor access unavailable")
    def test_agent_close_releases_pinned_file_skill_descriptor(self):
        with tempfile.TemporaryDirectory() as temporary:
            skill = FileSkill(Path(temporary))
            descriptor = skill._root_fd
            self.assertIsNotNone(descriptor)
            os.fstat(descriptor)
            agent = YukiCoreAgent(skills=[skill])
            agent.close()
            with self.assertRaises(OSError):
                os.fstat(descriptor)

    def test_agent_close_is_idempotent(self):
        skill = Mock()
        skill.name = "time"
        skill.description = "time"
        skill.risk = "low"
        skill.execute.return_value = None
        agent = YukiCoreAgent(registry=SkillRegistry((skill,)))
        agent.close()
        agent.close()
        skill.close.assert_called_once_with()

    def test_agent_context_manager_closes_registry(self):
        skill = Mock()
        skill.name = "time"
        skill.description = "time"
        skill.risk = "low"
        skill.execute.return_value = None
        with YukiCoreAgent(registry=SkillRegistry((skill,))) as agent:
            self.assertFalse(agent.closed)
        self.assertTrue(agent.closed)
        skill.close.assert_called_once_with()

    def test_closed_agent_fails_closed_for_skill_invocation(self):
        skill = Mock()
        skill.name = "time"
        skill.description = "time"
        skill.risk = "low"
        skill.execute.return_value = None
        agent = YukiCoreAgent(registry=SkillRegistry((skill,)))
        agent.close()
        result = agent.run_skill("time")
        self.assertFalse(result.ok)
        self.assertEqual(result.stage, "blocked")
        skill.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
