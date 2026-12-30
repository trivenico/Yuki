"""CLI-level tests proving durable tasks are wired through the approved skill runtime."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yuki
from core.approved_skill_runtime import ApprovedSkillRuntime
from core.approved_skill_wiring import SkillApprovalStore
from core.guarded_skill_runtime import OneShotSkillApprovals


class Registry:
    def __init__(self):
        self.skills = {}

    def register(self, skill):
        if skill.name in self.skills:
            raise ValueError("duplicate_skill")
        self.skills[skill.name] = skill

    def get(self, name):
        return self.skills.get(name)

    def describe(self):
        return [
            {"name": skill.name, "description": "test skill", "risk": skill.risk}
            for skill in self.skills.values()
        ]


class LowRiskSkill:
    name = "read_demo"
    risk = "low"
    requires_approval = False

    def __init__(self):
        self.calls = []

    def execute(self, argument=""):
        self.calls.append(argument)
        return {"ok": True, "message": "executed safely"}


class HighRiskSkill:
    name = "write_demo"
    risk = "high"
    requires_approval = True

    def __init__(self):
        self.calls = []

    def execute(self, argument=""):
        self.calls.append(argument)
        return {"ok": True, "message": "write completed"}


class DummyAgent:
    def ask(self, _message):
        return "unused"

    def status(self):
        return "test"


class DurableCliIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db = root / "durable.sqlite"
        self.low = LowRiskSkill()
        self.high = HighRiskSkill()
        self.approvals = OneShotSkillApprovals()
        self.approval_store = SkillApprovalStore(root / "approvals.sqlite")
        skills_root = root / "reviewed-skills"
        skills_root.mkdir()
        for skill in (self.low, self.high):
            manifest = {
                "name": skill.name,
                "description": "Test skill manifest",
                "risk": skill.risk,
                "permissions": [],
                "entrypoint": skill.name + ".py",
            }
            (skills_root / (skill.name + ".skill.json")).write_text(
                json.dumps(manifest), encoding="utf-8",
            )

        # Each CLI command rebuilds the runtime and registry. The exact
        # manifest digest has a persistent owner review; one-shot invocation
        # approval remains process-local and bound to the exact argument.
        def build_runtime():
            registry = Registry()
            runtime = ApprovedSkillRuntime(
                registry,
                self.approval_store,
                invocation_approvals=self.approvals,
            )
            candidates = runtime.discover(skills_root)
            for candidate in candidates:
                self.approval_store.approve(candidate, approved_by="test-owner")
            wired = runtime.wire_approved(
                candidates,
                {self.low.name: self.low, self.high.name: self.high},
            )
            if set(wired) != {self.low.name, self.high.name}:
                raise AssertionError("test skill manifests were not wired")
            return registry, runtime

        self.patches = [
            patch.object(yuki, "_DURABLE_TASK_DB", self.db),
            patch.object(yuki, "_build_approved_skill_runtime", build_runtime),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def command(self, message):
        return yuki.handle_command(message, [], [], DummyAgent(), None)

    def test_goal_submit_list_and_run_are_wired_end_to_end(self):
        created = self.command("/durable goal create")
        goal_id = created.split(": ", 1)[1]
        submitted = self.command(
            f"/durable task submit integration-key | {goal_id} | read_demo | hello"
        )
        self.assertIn("is queued", submitted)
        listing = self.command(f"/durable task list {goal_id}")
        self.assertIn("skill.invoke", listing)
        self.assertIn("queued", listing)
        # Durable execution consumes a fresh one-shot approval even for this
        # low-risk test skill; bind it to the exact submitted argument.
        self.approvals.approve(self.low.name, "hello")
        ran = self.command("/durable run")
        self.assertIn("succeeded", ran)
        self.assertEqual(self.low.calls, ["hello"])
        self.assertIn("succeeded", self.command(f"/durable task list {goal_id}"))

    def test_high_risk_task_requires_approval_bound_to_exact_argument(self):
        goal_id = self.command("/durable goal create").split(": ", 1)[1]
        self.command(f"/durable task submit high-key | {goal_id} | write_demo | approved-value")
        # Wrong argument approval must not authorize the queued task.
        self.command("/skill approve write_demo different-value")
        first = self.command("/durable run")
        self.assertIn("failed", first)
        self.assertEqual(self.high.calls, [])

        # The failed task terminally completed its goal; use a new goal for the retry.
        second_goal_id = self.command("/durable goal create").split(": ", 1)[1]
        self.command(f"/durable task submit high-key-2 | {second_goal_id} | write_demo | approved-value")
        self.command("/skill approve write_demo approved-value")
        second = self.command("/durable run")
        self.assertIn("succeeded", second)
        self.assertEqual(self.high.calls, ["approved-value"])

    def test_unknown_skill_cannot_be_queued(self):
        goal_id = self.command("/durable goal create").split(": ", 1)[1]
        response = self.command(f"/durable task submit unknown-key | {goal_id} | shell | whoami")
        self.assertIn("unregistered skill", response.lower())


if __name__ == "__main__":
    unittest.main()
