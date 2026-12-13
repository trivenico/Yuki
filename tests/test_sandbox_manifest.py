import unittest

from core.sandbox_manifest import (
    SandboxApprovalBinding, SandboxExecutionManifest, SandboxManifestError,
    require_matching_approval,
)
from core.sandbox_policy import SandboxPolicy


class SandboxManifestTests(unittest.TestCase):
    def make_manifest(self, **changes):
        values = {
            "source_digest": "a" * 64,
            "image": "python@sha256:" + "b" * 64,
            "policy": SandboxPolicy(),
            "command": ("python", "-m", "pytest", "tests"),
            "target": "unit-tests",
        }
        values.update(changes)
        return SandboxExecutionManifest(**values)

    def test_manifest_is_deterministic_and_digest_binds_policy(self):
        first = self.make_manifest()
        second = self.make_manifest()
        self.assertEqual(first.canonical_bytes(), second.canonical_bytes())
        self.assertEqual(first.digest, second.digest)
        changed = self.make_manifest(policy=SandboxPolicy(memory_mb=1024))
        self.assertNotEqual(first.digest, changed.digest)

    def test_approval_matches_exact_manifest(self):
        manifest = self.make_manifest()
        approval = SandboxApprovalBinding("approval-1", manifest.digest)
        require_matching_approval(manifest, approval)
        with self.assertRaisesRegex(SandboxManifestError, "does not match"):
            require_matching_approval(
                self.make_manifest(command=("python", "-c", "print('changed')")),
                approval,
            )

    def test_rejects_mutable_image_tag_and_invalid_source_digest(self):
        with self.assertRaises(SandboxManifestError):
            self.make_manifest(image="python:latest")
        with self.assertRaises(SandboxManifestError):
            self.make_manifest(source_digest="not-a-digest")

    def test_rejects_mutable_command_and_invalid_target(self):
        with self.assertRaises(SandboxManifestError):
            self.make_manifest(command=["python", "-m", "pytest"])
        with self.assertRaises(SandboxManifestError):
            self.make_manifest(target="")

    def test_rejects_absolute_and_traversal_targets(self):
        for target in ("/etc/passwd", "../outside", "tests/../../etc", "tests\\\\secret"):
            with self.subTest(target=target):
                with self.assertRaises(SandboxManifestError):
                    self.make_manifest(target=target)

    def test_approval_binding_requires_sha256(self):
        with self.assertRaises(SandboxManifestError):
            SandboxApprovalBinding("approval-2", "not-a-digest")


if __name__ == "__main__":
    unittest.main()
