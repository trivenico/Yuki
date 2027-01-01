import json
import tempfile
import unittest
from pathlib import Path

from companion import DEFAULT_PERSONA, EmotionState
from core.agent import YukiCoreAgent
from core.approved_skill_runtime import ApprovedSkillRuntime
from core.approved_skill_wiring import SkillApprovalStore
from core.permissions import ApprovalRequest, PermissionGate
from skills import FileSkill, SystemSkill, TimeSkill
from skills.registry import SkillRegistry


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

    def test_unknown_skill_is_blocked(self):
        agent = YukiCoreAgent([TimeSkill()], PermissionGate(lambda _: True))
        self.assertEqual(agent.run_skill("shell").stage, "blocked")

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

    def test_agent_uses_persistent_approved_runtime_when_configured(self):
        class ReviewedTimeSkill(TimeSkill):
            risk = "low"
            requires_approval = False

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "time.skill.json").write_text(json.dumps({
                "name": "time", "description": "Read the current time",
                "risk": "low", "permissions": [], "entrypoint": "time.py",
            }), encoding="utf-8")
            registry = SkillRegistry()
            skill = ReviewedTimeSkill()
            store = SkillApprovalStore(root / "approvals.sqlite3")
            runtime = ApprovedSkillRuntime(registry, store)
            candidate = runtime.discover(root)[0]
            store.approve(candidate, approved_by="operator")
            self.assertEqual(
                runtime.wire_approved((candidate,), {"time": skill}),
                ("time",),
            )
            agent = YukiCoreAgent(
                permission_gate=PermissionGate(lambda _: True),
                registry=registry,
                approved_skill_runtime=runtime,
            )
            result = agent.run_skill("time")
            self.assertTrue(result.ok)
            self.assertEqual(result.stage, "report")
            self.assertFalse(runtime.invocation_approvals.consume("time", ""))

    def test_agent_runtime_mode_blocks_skills_without_persistent_review(self):
        class TrackedTimeSkill(TimeSkill):
            def __init__(self):
                self.executed = False
            def execute(self, argument=""):
                self.executed = True
                return super().execute(argument)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "time.skill.json").write_text(json.dumps({
                "name": "time", "description": "Read the current time",
                "risk": "low", "permissions": [], "entrypoint": "time.py",
            }), encoding="utf-8")
            skill = TrackedTimeSkill()
            registry = SkillRegistry([skill])
            runtime = ApprovedSkillRuntime(registry, SkillApprovalStore(root / "approvals.sqlite3"))
            runtime.discover(root)
            agent = YukiCoreAgent(
                permission_gate=PermissionGate(lambda _: True),
                registry=registry,
                approved_skill_runtime=runtime,
            )
            result = agent.run_skill("time")
            self.assertFalse(result.ok)
            self.assertEqual(result.stage, "persistent_approval_required")
            self.assertFalse(skill.executed)

    def test_trusted_builtin_uses_normal_guarded_invocation_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill = TimeSkill()
            registry = SkillRegistry([skill])
            runtime = ApprovedSkillRuntime(
                registry,
                SkillApprovalStore(root / "approvals.sqlite3"),
                trusted_builtin_names={"time"},
            )
            agent = YukiCoreAgent(
                permission_gate=PermissionGate(lambda _: True),
                registry=registry,
                approved_skill_runtime=runtime,
            )
            result = agent.run_skill("time")
            self.assertTrue(result.ok)
            self.assertEqual(result.stage, "report")

    def test_trusted_builtin_cannot_bypass_required_runtime_audit(self):
        class TrackedTimeSkill(TimeSkill):
            risk = "low"
            requires_approval = False

            def __init__(self):
                self.executed = False

            def execute(self, argument=""):
                self.executed = True
                return super().execute(argument)

        with tempfile.TemporaryDirectory() as directory:
            skill = TrackedTimeSkill()
            registry = SkillRegistry([skill])
            runtime = ApprovedSkillRuntime(
                registry,
                SkillApprovalStore(Path(directory) / "approvals.sqlite3"),
                require_audit=True,
                audit=lambda _action, _status: False,
            )
            agent = YukiCoreAgent(
                permission_gate=PermissionGate(lambda _: True),
                registry=registry,
                approved_skill_runtime=runtime,
            )

            result = agent.run_skill("time")

            self.assertFalse(result.ok)
            self.assertEqual(result.stage, "audit_unavailable")
            self.assertFalse(skill.executed)

    def test_agent_rejects_approved_runtime_for_different_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = ApprovedSkillRuntime(
                SkillRegistry([TimeSkill()]),
                SkillApprovalStore(root / "approvals.sqlite3"),
            )
            with self.assertRaisesRegex(ValueError, "exact skill registry"):
                YukiCoreAgent([TimeSkill()], approved_skill_runtime=runtime)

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
