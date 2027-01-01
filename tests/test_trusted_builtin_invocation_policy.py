"""Regression tests for exact-identity trusted built-in invocation policy."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from core.approved_skill_runtime import ApprovedSkillRuntime
from core.approved_skill_wiring import SkillApprovalStore
from core.guarded_skill_runtime import OneShotSkillApprovals


class Registry:
    def __init__(self, *skills):
        self.items = {skill.name: skill for skill in skills}
        self.trusted_builtin_instances = dict(self.items)
        self.trusted_builtin_names = frozenset(self.items)

    def get(self, name):
        return self.items.get(name)


class LowRiskSkill:
    name = "local_read"
    risk = "low"
    requires_approval = False

    def execute(self, argument=""):
        return {"ok": True, "message": "read:" + argument}


class HighRiskSkill:
    name = "local_write"
    risk = "high"
    requires_approval = True

    def __init__(self):
        self.executed = []

    def execute(self, argument=""):
        self.executed.append(argument)
        return {"ok": True, "message": "write:" + argument}


class TrustedBuiltinInvocationPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SkillApprovalStore(Path(self.temp.name) / "approvals.sqlite3")
        self.approvals = OneShotSkillApprovals()
        self.events = []

    def runtime(self, registry):
        return ApprovedSkillRuntime(
            registry,
            self.store,
            invocation_approvals=self.approvals,
            audit=lambda action, status: self.events.append((action, status)),
            require_audit=True,
        )

    def test_low_risk_builtin_keeps_risk_based_dispatch_policy(self):
        skill = LowRiskSkill()
        runtime = self.runtime(Registry(skill))
        result = runtime.invoke(skill.name, "hello")
        self.assertTrue(result.ok)
        self.assertEqual(result.message, "read:hello")

    def test_high_risk_builtin_requires_exact_one_shot_approval(self):
        skill = HighRiskSkill()
        runtime = self.runtime(Registry(skill))

        blocked = runtime.invoke(skill.name, "deploy")
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.status, "approval_required")
        self.assertEqual(skill.executed, [])

        runtime.approve_invocation(skill.name, "deploy")
        allowed = runtime.invoke(skill.name, "deploy")
        self.assertTrue(allowed.ok)
        self.assertEqual(skill.executed, ["deploy"])

        replay = runtime.invoke(skill.name, "deploy")
        self.assertFalse(replay.ok)
        self.assertEqual(replay.status, "approval_required")
        self.assertEqual(skill.executed, ["deploy"])

    def test_builtin_replacement_loses_trust_and_cannot_be_approved(self):
        original = HighRiskSkill()
        replacement = HighRiskSkill()
        registry = Registry(original)
        runtime = self.runtime(registry)

        registry.items[original.name] = replacement

        with self.assertRaisesRegex(ValueError, "persistent skill review"):
            runtime.approve_invocation(original.name, "deploy")
        result = runtime.invoke(original.name, "deploy")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "persistent_approval_required")
        self.assertEqual(replacement.executed, [])

    def test_builtin_trust_is_not_inferred_from_name_alone(self):
        original = HighRiskSkill()
        replacement = HighRiskSkill()
        registry = Registry(original)
        registry.trusted_builtin_names = frozenset({original.name})
        registry.trusted_builtin_instances = {original.name: original}
        runtime = self.runtime(registry)

        registry.items[original.name] = replacement
        self.assertTrue(runtime.manages(original.name))
        self.assertEqual(
            runtime.invoke(original.name, "deploy").status,
            "persistent_approval_required",
        )


if __name__ == "__main__":
    unittest.main()
