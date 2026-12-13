import tempfile
import unittest
from pathlib import Path

from companion import DEFAULT_PERSONA, EmotionState
from core.agent import YukiCoreAgent
from core.permissions import ApprovalRequest, PermissionGate
from skills import FileSkill, SystemSkill, TimeSkill


class CompanionSkillAgentTests(unittest.TestCase):
    def test_persona_uses_yuki_wake_word(self):
        self.assertEqual(DEFAULT_PERSONA.wake_word, "Yuki")
        self.assertIn("Hai, Master", DEFAULT_PERSONA.greeting)

    def test_emotion_rejects_unknown_tone(self):
        state = EmotionState()
        with self.assertRaises(ValueError):
            state.set_tone("mind_reading")

    def test_gate_fails_closed_without_approver(self):
        self.assertFalse(PermissionGate().request("skill:time", "show time"))

    def test_gate_requires_true_boolean(self):
        gate = PermissionGate(lambda request: 1)
        self.assertFalse(gate.request("skill:time", "show time"))

    def test_approved_time_skill_runs(self):
        seen = []
        gate = PermissionGate(lambda request: seen.append(request) or True)
        agent = YukiCoreAgent([TimeSkill()], gate)
        result = agent.run_skill("time")
        self.assertTrue(result.ok)
        self.assertEqual(result.stage, "report")
        self.assertIsInstance(seen[0], ApprovalRequest)

    def test_unapproved_skill_does_not_run(self):
        agent = YukiCoreAgent([TimeSkill()])
        result = agent.run_skill("time")
        self.assertFalse(result.ok)
        self.assertEqual(result.stage, "permission_denied")

    def test_unknown_skill_is_blocked_and_audited_without_arguments(self):
        events = []
        agent = YukiCoreAgent(
            [TimeSkill()], PermissionGate(lambda _: True),
            audit=lambda action, status: events.append((action, status)),
        )
        self.assertEqual(agent.run_skill("shell", "private argument").stage, "blocked")
        self.assertEqual(events, [("skill:shell:invoke", "blocked")])
        self.assertNotIn("private argument", repr(events))

    def test_denied_invocation_is_audited_without_argument_content(self):
        events = []
        agent = YukiCoreAgent(
            [TimeSkill()], PermissionGate(),
            audit=lambda action, status: events.append((action, status)),
        )
        result = agent.run_skill("time", "secret input")
        self.assertEqual(result.stage, "permission_denied")
        self.assertEqual(events, [("skill:time:invoke", "denied")])
        self.assertNotIn("secret input", repr(events))

    def test_successful_invocation_is_audited(self):
        events = []
        agent = YukiCoreAgent(
            [TimeSkill()], PermissionGate(lambda _: True),
            audit=lambda action, status: events.append((action, status)),
        )
        self.assertTrue(agent.run_skill("time").ok)
        self.assertEqual(events, [("skill:time:invoke", "completed")])

    def test_audit_failure_does_not_change_skill_authorization_or_result(self):
        agent = YukiCoreAgent(
            [TimeSkill()], PermissionGate(lambda _: True),
            audit=lambda *_: (_ for _ in ()).throw(OSError("audit unavailable")),
        )
        self.assertTrue(agent.run_skill("time").ok)

    def test_file_skill_lists_only_inside_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "folder").mkdir()
            (root / "note.txt").write_text("private contents", encoding="utf-8")
            skill = FileSkill(root)
            result = skill.execute(".")
            self.assertTrue(result.ok)
            self.assertEqual({entry["name"] for entry in result.data}, {"folder", "note.txt"})
            outside = skill.execute("../")
            self.assertFalse(outside.ok)
            self.assertNotIn("private contents", str(result.data))

    def test_read_only_system_skill(self):
        result = SystemSkill().execute()
        self.assertTrue(result.ok)
        self.assertIn("python", result.data)

    def test_permission_request_is_bound_to_argument_fingerprint(self):
        seen = []
        gate = PermissionGate(lambda request: seen.append(request) or True)
        agent = YukiCoreAgent([TimeSkill()], gate)
        self.assertTrue(agent.run_skill("time", "first-sensitive-argument").ok)
        self.assertTrue(agent.run_skill("time", "second-sensitive-argument").ok)
        self.assertNotEqual(seen[0].action, seen[1].action)
        self.assertIn(":sha256:", seen[0].action)
        self.assertNotIn("first-sensitive-argument", seen[0].action)
        self.assertNotIn("first-sensitive-argument", seen[0].reason)

    def test_invalid_argument_is_rejected_before_permission_prompt(self):
        seen = []
        agent = YukiCoreAgent([TimeSkill()], PermissionGate(lambda request: seen.append(request) or True))
        invalid_type = agent.run_skill("time", object())
        self.assertEqual(invalid_type.stage, "invalid_argument")
        oversized = agent.run_skill("time", "x" * 20001)
        self.assertEqual(oversized.stage, "invalid_argument")
        invalid_utf8 = agent.run_skill("time", chr(0xD800))
        self.assertEqual(invalid_utf8.stage, "invalid_argument")
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
