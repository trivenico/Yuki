"""Regression tests for the bounded, non-importing skill inventory."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from skills.skill_catalog import discover_skill_candidates


class SkillCatalogInventoryTests(unittest.TestCase):
    def test_scan_does_not_execute_candidate_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "executed.txt"
            (root / "sample_skill.py").write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n"
                "class SampleSkill(Skill):\n"
                "    def run(self, argument=''): return argument\n",
                encoding="utf-8",
            )
            report = discover_skill_candidates(root)
            self.assertEqual([item.module for item in report.candidates], ["sample_skill"])
            self.assertFalse(marker.exists())
            self.assertTrue(report.candidates[0].class_names == ("SampleSkill",))

    def test_scan_rejects_symlinked_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            root.mkdir()
            outside = Path(tmp) / "outside.py"
            outside.write_text("class OutsideSkill(Skill): pass\n", encoding="utf-8")
            link = root / "linked_skill.py"
            try:
                link.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation is unavailable")
            report = discover_skill_candidates(root)
            self.assertEqual(report.candidates, ())
            self.assertIn("symlink", report.skipped[0]["reason"])

    def test_scan_bounds_directory_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("a.py", "b.py", "c.py"):
                (root / name).write_text("def helper(): pass\n", encoding="utf-8")
            report = discover_skill_candidates(root, max_files=2)
            self.assertTrue(any("entry limit" in item["reason"] for item in report.skipped))

    def test_scan_bounds_source_bytes_and_reports_syntax_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "large_skill.py").write_text("#" + "x" * (512 * 1024), encoding="utf-8")
            (root / "broken.py").write_text("class BrokenSkill(Skill):\n def run(:\n", encoding="utf-8")
            report = discover_skill_candidates(root)
            reasons = {item["module"]: item["reason"] for item in report.skipped}
            errors = {item["module"]: item["error"] for item in report.failed}
            self.assertIn("size limit", reasons["large_skill"])
            self.assertEqual(errors["broken"], "SyntaxError")

    def test_scan_rejects_symlinked_package_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            real.mkdir()
            alias = Path(tmp) / "alias"
            try:
                alias.symlink_to(real, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation is unavailable")
            with self.assertRaises(ValueError):
                discover_skill_candidates(alias)


if __name__ == "__main__":
    unittest.main()
