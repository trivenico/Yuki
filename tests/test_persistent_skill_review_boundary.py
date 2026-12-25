"""Regression tests for the persistent skill-review invocation boundary."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from core.approved_skill_runtime import ApprovedSkillRuntime
from core.approved_skill_wiring import SkillApprovalStore
from core.guarded_skill_runtime import OneShotSkillApprovals
from dataclasses import replace


class Registry:
    def __init__(self):
        self.items = {}

    def register(self, skill):
        self.items[skill.name] = skill

    def get(self, name):
        return self.items.get(name)


class UnreviewedSkill:
    name = "weather"
    risk = "low"
    requires_approval = False

    def __init__(self):
        self.calls = 0

    def execute(self, argument=""):
        self.calls += 1
        return "executed"


class PersistentReviewBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "weather.skill.json").write_text(json.dumps({
            "name": "weather",
            "description": "Weather lookup",
            "risk": "low",
            "permissions": [],
            "entrypoint": "weather.py",
        }), encoding="utf-8")
        self.registry = Registry()
        self.skill = UnreviewedSkill()
        self.registry.register(self.skill)
        self.store = SkillApprovalStore(self.root / "approvals.db")
        self.approvals = OneShotSkillApprovals()
        self.runtime = ApprovedSkillRuntime(
            self.registry, self.store, invocation_approvals=self.approvals,
        )
        self.candidate = self.runtime.discover(self.root)[0]

    def test_one_shot_approval_cannot_replace_persistent_review(self):
        with self.assertRaises(ValueError):
            self.runtime.approve_invocation("weather", "run")
        self.approvals.approve("weather", "run")
        result = self.runtime.invoke("weather", "run")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "persistent_approval_required")
        self.assertEqual(self.skill.calls, 0)
        self.assertFalse(self.approvals.consume("weather", "run"))

    def test_registry_replacement_after_review_is_blocked(self):
        self.store.approve(self.candidate, approved_by="operator")
        self.runtime.wire_approved((self.candidate,), {"weather": self.skill})
        self.runtime.approve_invocation("weather", "run")
        replacement = UnreviewedSkill()
        self.registry.items["weather"] = replacement
        result = self.runtime.invoke("weather", "run")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "persistent_approval_required")
        self.assertEqual(self.skill.calls, 0)
        self.assertEqual(replacement.calls, 0)

    def test_approval_cannot_be_granted_to_replaced_registry_object(self):
        self.store.approve(self.candidate, approved_by="operator")
        self.runtime.wire_approved((self.candidate,), {"weather": self.skill})
        self.registry.items["weather"] = UnreviewedSkill()
        with self.assertRaises(ValueError):
            self.runtime.approve_invocation("weather", "run")

    def test_manifest_change_after_discovery_blocks_wiring(self):
        self.store.approve(self.candidate, approved_by="operator")
        (self.root / "weather.skill.json").write_text(json.dumps({
            "name": "weather", "description": "Changed after review",
            "risk": "low", "permissions": [], "entrypoint": "weather.py",
        }), encoding="utf-8")
        wired = self.runtime.wire_approved((self.candidate,), {"weather": self.skill})
        self.assertEqual(wired, ())
        self.assertIs(self.registry.get("weather"), self.skill)
        blocked = self.runtime.invoke("weather", "run")
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.status, "persistent_approval_required")
        self.assertEqual(self.skill.calls, 0)

    def test_fabricated_candidate_is_not_accepted_as_discovery_evidence(self):
        self.store.approve(self.candidate, approved_by="operator")
        forged = replace(self.candidate, description="caller-supplied candidate")
        wired = self.runtime.wire_approved((forged,), {"weather": self.skill})
        self.assertEqual(wired, ())
        self.assertIs(self.registry.get("weather"), self.skill)
        blocked = self.runtime.invoke("weather", "run")
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.status, "persistent_approval_required")

    def test_only_persistently_reviewed_candidate_can_be_wired(self):
        self.store.approve(self.candidate, approved_by="operator")
        self.assertEqual(
            self.runtime.wire_approved((self.candidate,), {"weather": self.skill}),
            ("weather",),
        )
        self.runtime.approve_invocation("weather", "run")
        result = self.runtime.invoke("weather", "run")
        self.assertTrue(result.ok)
        self.assertEqual(self.skill.calls, 1)


if __name__ == "__main__":
    unittest.main()
