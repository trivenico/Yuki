"""Read-only proposal artifact and evidence verifier tests."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from core.skill_proposal_evidence import (
    SkillProposalEvidenceError,
    SkillProposalEvidenceVerifier,
)


class SkillProposalEvidenceVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "proposals").mkdir()
        (self.root / "evidence").mkdir()
        (self.root / "proposals" / "candidate.py").write_bytes(b"# inert candidate bytes\n")
        (self.root / "evidence" / "test-report.txt").write_bytes(b"tests: reviewed\n")
        self.verifier = SkillProposalEvidenceVerifier(self.root)

    def test_artifact_and_evidence_are_hashed_without_execution(self):
        artifact = self.verifier.verify_artifact("proposals/candidate.py")
        evidence = self.verifier.verify_evidence(
            kind="test", relative_path="evidence/test-report.txt",
        )
        self.assertEqual(artifact, hashlib.sha256(b"# inert candidate bytes\n").hexdigest())
        self.assertEqual(evidence, {
            "kind": "test",
            "sha256": hashlib.sha256(b"tests: reviewed\n").hexdigest(),
        })

    def test_rejects_absolute_and_traversal_paths(self):
        for path in ("/etc/passwd", "../outside", "proposals/../../outside"):
            with self.subTest(path=path), self.assertRaises(SkillProposalEvidenceError):
                self.verifier.verify_artifact(path)

    def test_rejects_symlink_components(self):
        target = self.root / "evidence" / "test-report.txt"
        link = self.root / "proposals" / "linked.txt"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable on this platform")
        with self.assertRaisesRegex(SkillProposalEvidenceError, "symlink"):
            self.verifier.verify_artifact("proposals/linked.txt")

    def test_rejects_missing_non_regular_and_oversized_files(self):
        with self.assertRaises(SkillProposalEvidenceError):
            self.verifier.verify_artifact("proposals/missing.py")
        with self.assertRaises(SkillProposalEvidenceError):
            self.verifier.verify_artifact("proposals")
        (self.root / "proposals" / "large.bin").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(SkillProposalEvidenceError, "too_large"):
            self.verifier.verify_artifact("proposals/large.bin")

    def test_rejects_invalid_evidence_kind(self):
        with self.assertRaises(ValueError):
            self.verifier.verify_evidence(
                kind="execute_unreviewed", relative_path="evidence/test-report.txt",
            )


if __name__ == "__main__":
    unittest.main()
