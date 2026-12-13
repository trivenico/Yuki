"""Tests for persistent approvals and approved skill wiring."""
from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from core.approved_skill_wiring import ApprovedSkillWiringService, SkillApprovalStore, SkillWiringError
from skills.metadata_discovery import discover_skill_manifests


class Skill:
    name = "weather"
    def execute(self, argument=""):
        return argument


class Registry:
    def __init__(self):
        self.items = {}
    def register(self, skill):
        if skill.name in self.items:
            raise ValueError("duplicate")
        self.items[skill.name] = skill


class ApprovedSkillWiringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manifest_path = self.root / "weather.skill.json"
        self.manifest_path.write_text(json.dumps({
            "name": "weather", "description": "Weather lookup",
            "risk": "low", "permissions": ["network"], "entrypoint": "weather.py",
        }), encoding="utf-8")
        self.candidate = discover_skill_manifests(self.root)[0]
        self.db = self.root / "approvals.sqlite3"
        self.store = SkillApprovalStore(self.db)
        self.registry = Registry()
        self.service = ApprovedSkillWiringService(self.registry, self.store)

    def test_approval_database_is_private_on_posix(self):
        if os.name != "posix":
            self.skipTest("POSIX mode bits are not portable to Windows")
        self.assertEqual(stat.S_IMODE(Path(self.store.database).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(Path(self.store.database).parent.stat().st_mode), 0o700)

    def test_approval_database_rejects_symlink_target(self):
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks are unavailable")
        target = self.root / "unrelated.sqlite3"
        target.write_text("do not replace", encoding="utf-8")
        link = self.root / "approval-link.sqlite3"
        link.symlink_to(target)
        with self.assertRaises(ValueError):
            SkillApprovalStore(link)
        self.assertEqual(target.read_text(encoding="utf-8"), "do not replace")

    def test_not_approved_candidate_is_not_wired(self):
        result = self.service.wire_approved((self.candidate,), {"weather": Skill()})
        self.assertEqual(result, ())
        self.assertEqual(self.registry.items, {})

    def test_approved_candidate_wires_only_supplied_trusted_instance(self):
        self.store.approve(self.candidate, approved_by="operator")
        result = self.service.wire_approved((self.candidate,), {"weather": Skill()})
        self.assertEqual(result, ("weather",))
        self.assertIn("weather", self.registry.items)

    def test_manifest_change_invalidates_approval(self):
        self.store.approve(self.candidate, approved_by="operator")
        self.manifest_path.write_text(self.manifest_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
        changed = discover_skill_manifests(self.root)[0]
        self.assertFalse(self.store.is_approved(changed))
        self.assertEqual(self.service.wire_approved((changed,), {"weather": Skill()}), ())

    def test_revocation_prevents_future_wiring(self):
        self.store.approve(self.candidate, approved_by="operator")
        self.assertTrue(self.store.revoke(self.candidate.name, self.candidate.content_sha256))
        self.assertFalse(self.store.is_approved(self.candidate))
        self.assertEqual(self.service.wire_approved((self.candidate,), {"weather": Skill()}), ())

    def test_persistent_approval_survives_store_recreation(self):
        self.store.approve(self.candidate, approved_by="operator")
        self.assertTrue(SkillApprovalStore(self.db).is_approved(self.candidate))

    def test_list_approvals_reports_active_and_revoked_digests(self):
        self.store.approve(self.candidate, approved_by="operator")
        self.assertEqual(self.store.list_approvals(), ({
            "name": "weather",
            "manifest_sha256": self.candidate.content_sha256,
            "approved_by": "operator",
            "approved_at": self.store.list_approvals()[0]["approved_at"],
            "revoked": False,
        },))
        self.store.revoke(self.candidate.name, self.candidate.content_sha256)
        self.assertTrue(self.store.list_approvals()[0]["revoked"])
        self.assertEqual(self.store.list_approvals(include_revoked=False), ())

    def test_missing_instance_never_imports_entrypoint(self):
        self.store.approve(self.candidate, approved_by="operator")
        self.assertEqual(self.service.wire_approved((self.candidate,), {}), ())


if __name__ == "__main__":
    unittest.main()
