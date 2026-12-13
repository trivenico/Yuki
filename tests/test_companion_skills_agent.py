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

    def test_persistently_managed_skill_uses_review_runtime_after_human_approval(self):
        class ReviewRuntime:
            def __init__(self):
                self.events = []

            def manages(self, name):
                self.events.append(("manages", name))
                return True

            def approve_invocation(self, name, argument):
                self.events.append(("approve", name, argument))

            def invoke(self, name, argument):
                self.events.append(("invoke", name, argument))
                return type("Result", (), {
                    "ok": True, "message": "reviewed skill executed", "data": {"safe": True},
                })()

        review = ReviewRuntime()
        prompts = []
        agent = YukiCoreAgent(
            [TimeSkill()],
            PermissionGate(lambda request: prompts.append(request) or True),
            approved_skill_runtime=review,
        )
        result = agent.run_skill("time", "exact argument")

        self.assertTrue(result.ok)
        self.assertEqual(result.message, "reviewed skill executed")
        self.assertEqual(result.data, {"safe": True})
        self.assertEqual([event[0] for event in review.events], ["manages", "approve", "invoke"])
        self.assertEqual(review.events[1], ("approve", "time", "exact argument"))
        self.assertEqual(len(prompts), 1)

    def test_builtin_skill_keeps_existing_guard_when_not_persistently_managed(self):
        class ReviewRuntime:
            def manages(self, _name):
                return False

        prompts = []
        agent = YukiCoreAgent(
            [TimeSkill()],
            PermissionGate(lambda request: prompts.append(request) or True),
            approved_skill_runtime=ReviewRuntime(),
        )
        result = agent.run_skill("time")
        self.assertTrue(result.ok)
        self.assertEqual(len(prompts), 1)

    def test_persistent_review_runtime_failure_fails_closed(self):
        class BrokenReviewRuntime:
            def manages(self, _name):
                raise RuntimeError("approval database unavailable")

        prompts = []
        agent = YukiCoreAgent(
            [TimeSkill()],
            PermissionGate(lambda request: prompts.append(request) or True),
            approved_skill_runtime=BrokenReviewRuntime(),
        )
        result = agent.run_skill("time")
        self.assertFalse(result.ok)
        self.assertEqual(result.stage, "persistent_approval_unavailable")
        self.assertEqual(len(prompts), 1)

    def test_unknown_skill_is_blocked(self):
        agent = YukiCoreAgent([TimeSkill()], PermissionGate(lambda _: True))
        self.assertEqual(agent.run_skill("shell").stage, "blocked")

    def test_skill_invocation_audit_records_only_metadata(self):
        events = []
        agent = YukiCoreAgent(
            [TimeSkill()], PermissionGate(lambda _: True),
            audit=lambda action, status: events.append((action, status)),
        )
        result = agent.run_skill("time", "private argument")
        self.assertTrue(result.ok)
        self.assertEqual(events, [("skill:time:invoke", "completed")])
        self.assertNotIn("private argument", repr(events))

    def test_denied_invalid_and_unknown_skill_invocations_are_audited(self):
        events = []
        agent = YukiCoreAgent(
            [TimeSkill()], PermissionGate(),
            audit=lambda action, status: events.append((action, status)),
        )
        denied = agent.run_skill("time", "secret")
        invalid = agent.run_skill("time", object())
        missing = agent.run_skill("unknown")
        self.assertEqual(denied.stage, "permission_denied")
        self.assertEqual(invalid.stage, "invalid_argument")
        self.assertEqual(missing.stage, "blocked")
        self.assertEqual(events, [
            ("skill:time:invoke", "denied"),
            ("skill:time:invoke", "invalid"),
            ("skill:unknown:invoke", "blocked"),
        ])
        self.assertNotIn("secret", repr(events))

    def test_audit_sink_failure_does_not_grant_or_change_skill_execution(self):
        denied = YukiCoreAgent(
            [TimeSkill()], PermissionGate(),
            audit=lambda *_: (_ for _ in ()).throw(OSError("audit unavailable")),
        )
        self.assertEqual(denied.run_skill("time").stage, "permission_denied")
        allowed = YukiCoreAgent(
            [TimeSkill()], PermissionGate(lambda _: True),
            audit=lambda *_: (_ for _ in ()).throw(OSError("audit unavailable")),
        )
        self.assertTrue(allowed.run_skill("time").ok)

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
