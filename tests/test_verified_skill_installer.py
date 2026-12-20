import json
import os
import tempfile
import unittest
from pathlib import Path

from core.verified_skill_installer import install_verified_skill


COMMIT = "a" * 40


def make_verified_tree():
    manifest = (
        b"---\nname: test-research\ndescription: Research guidance\n"
        b"---\nUse reliable sources and cite evidence.\n"
    )
    extra = b"Keep notes in a structured format.\n"
    import hashlib
    def blob_sha(content):
        return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
    from core.skill_resource_preview import SkillResource, SkillTreePreview
    from core.skill_resource_verification import verify_skill_tree_blobs
    preview = SkillTreePreview(
        repository="example/skills",
        commit=COMMIT,
        skill_path="skills/research",
        resources=(
            SkillResource("SKILL.md", blob_sha(manifest), len(manifest), "md"),
            SkillResource("references/notes.md", blob_sha(extra), len(extra), "md"),
        ),
        unsupported=(),
        total_bytes=len(manifest) + len(extra),
        tree_complete=True,
    )
    return verify_skill_tree_blobs(preview, {
        "SKILL.md": manifest,
        "references/notes.md": extra,
    })


class VerifiedSkillInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "installed"
        self.tree = make_verified_tree()
        self.calls = []

    def approval(self, **kwargs):
        self.calls.append(kwargs)
        return True

    def install(self):
        return install_verified_skill(
            self.tree, owner_id="owner-123", confirm=True,
            verify_owner_approval=self.approval, directory=self.root,
        )

    def test_requires_explicit_confirmation_and_trusted_approval(self):
        with self.assertRaisesRegex(PermissionError, "confirmation_required"):
            install_verified_skill(
                self.tree, owner_id="owner-123", confirm=False,
                verify_owner_approval=self.approval, directory=self.root,
            )
        with self.assertRaisesRegex(PermissionError, "approval_unavailable"):
            install_verified_skill(
                self.tree, owner_id="owner-123", confirm=True,
                verify_owner_approval=None, directory=self.root,
            )
        self.assertEqual(self.calls, [])

    def test_approval_is_bound_to_exact_full_tree_digest(self):
        result = self.install()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["operation"], "install")
        self.assertEqual(self.calls[0]["repository"], "example/skills")
        self.assertEqual(self.calls[0]["commit"], COMMIT)
        self.assertEqual(self.calls[0]["skill_path"], "skills/research")
        self.assertEqual(self.calls[0]["tree_digest"], result.tree_digest)
        from core.verified_skill_installer import verified_skill_tree_digest
        self.assertEqual(verified_skill_tree_digest(self.tree), result.tree_digest)
        self.assertEqual(self.calls[0]["owner_id"], "owner-123")

    def test_installs_verified_files_and_provenance_atomically(self):
        result = self.install()
        self.assertTrue((result.directory / "SKILL.md").is_file())
        self.assertEqual(
            (result.directory / "references" / "notes.md").read_bytes(),
            b"Keep notes in a structured format.\n",
        )
        provenance = json.loads((result.directory / "YUKI_PROVENANCE.json").read_text())
        self.assertEqual(provenance["tree_digest"], result.tree_digest)
        self.assertFalse(provenance["execution_enabled"])
        self.assertEqual(provenance["trust_state"], "installed_untrusted")
        self.assertEqual(result.resource_count, 2)
        self.assertTrue((self.root / ".install.lock").is_file())

    def test_refuses_reinstall_of_same_immutable_version(self):
        self.install()
        with self.assertRaisesRegex(FileExistsError, "already_installed"):
            self.install()

    def test_denied_or_unavailable_approval_writes_nothing(self):
        def denied(**kwargs):
            return False
        with self.assertRaisesRegex(PermissionError, "approval_required"):
            install_verified_skill(
                self.tree, owner_id="owner-123", confirm=True,
                verify_owner_approval=denied, directory=self.root,
            )
        self.assertFalse(self.root.exists())

    def test_approval_exception_is_sanitized_and_writes_nothing(self):
        def failed(**kwargs):
            raise RuntimeError("secret-bearing approval backend detail")
        with self.assertRaisesRegex(PermissionError, "verification_failed") as raised:
            install_verified_skill(
                self.tree, owner_id="owner-123", confirm=True,
                verify_owner_approval=failed, directory=self.root,
            )
        self.assertTrue(raised.exception.__suppress_context__)
        self.assertFalse(self.root.exists())

    def test_rejects_existing_symlink_install_root(self):
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks unavailable")
        real = Path(self.temp.name) / "real"
        real.mkdir()
        linked = Path(self.temp.name) / "linked"
        try:
            linked.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation not permitted")
        with self.assertRaisesRegex(ValueError, "root_reparse_point"):
            install_verified_skill(
                self.tree, owner_id="owner-123", confirm=True,
                verify_owner_approval=self.approval, directory=linked,
            )
        self.assertEqual(list(real.iterdir()), [])

    def test_rejects_forged_blob_digest_before_approval(self):
        from dataclasses import replace
        forged_resource = replace(self.tree.resources[1], sha="b" * 40)
        forged = replace(self.tree, resources=(self.tree.resources[0], forged_resource))
        with self.assertRaisesRegex(ValueError, "digest_mismatch"):
            install_verified_skill(
                forged, owner_id="owner-123", confirm=True,
                verify_owner_approval=self.approval, directory=self.root,
            )
        self.assertEqual(self.calls, [])
        self.assertFalse(self.root.exists())

    def test_live_transaction_lock_fails_closed(self):
        from unittest.mock import patch
        import core.verified_skill_installer as installer
        self.root.mkdir(mode=0o700, parents=True)
        with patch.object(
            installer, "_installation_lock",
            side_effect=RuntimeError("skill_install_transaction_busy"),
        ):
            with self.assertRaisesRegex(RuntimeError, "transaction_busy"):
                self.install()
        self.assertFalse(any(path.name.startswith(".skill-stage-") for path in self.root.iterdir()))

    def test_rejects_windows_alternate_data_stream_and_reserved_paths(self):
        from dataclasses import replace
        from core.skill_resource_verification import VerifiedSkillResource
        for unsafe_path in ("notes:secret.md", "CON.txt", "trailing-dot."):
            with self.subTest(path=unsafe_path):
                unsafe = replace(
                    self.tree,
                    resources=(self.tree.resources[0], VerifiedSkillResource(
                        unsafe_path, self.tree.resources[1].sha,
                        self.tree.resources[1].size, self.tree.resources[1].content,
                    )),
                )
                with self.assertRaisesRegex(ValueError, "path_invalid"):
                    install_verified_skill(
                        unsafe, owner_id="owner-123", confirm=True,
                        verify_owner_approval=self.approval, directory=self.root,
                    )
        self.assertEqual(self.calls, [])

    def test_rejects_casefolded_directory_and_file_directory_collisions(self):
        from dataclasses import replace
        import hashlib
        from core.skill_resource_verification import VerifiedSkillResource
        def resource(path, content):
            header = b"blob " + str(len(content)).encode("ascii") + b"\\0"
            sha = hashlib.sha1(header + content).hexdigest()
            return VerifiedSkillResource(path, sha, len(content), content)
        manifest = self.tree.resources[0]
        collision_sets = (
            (resource("Refs/one.md", b"one"), resource("refs/two.md", b"two")),
            (resource("notes.md", b"file"), resource("notes.md/child.txt", b"child")),
        )
        for colliding in collision_sets:
            with self.subTest(paths=[item.path for item in colliding]):
                candidate = replace(
                    self.tree, resources=(manifest, *colliding),
                    total_bytes=manifest.size + sum(item.size for item in colliding),
                )
                with self.assertRaisesRegex(ValueError, "path_collision"):
                    install_verified_skill(
                        candidate, owner_id="owner-123", confirm=True,
                        verify_owner_approval=self.approval, directory=self.root,
                    )
        self.assertEqual(self.calls, [])
        self.assertFalse(self.root.exists())

    def test_rejects_unsafe_verified_paths_before_approval(self):
        from dataclasses import replace
        from core.skill_resource_verification import VerifiedSkillResource
        unsafe = replace(
            self.tree,
            resources=self.tree.resources + (
                VerifiedSkillResource("../escape", "b" * 40, 0, b""),
            ),
            total_bytes=self.tree.total_bytes,
        )
        with self.assertRaisesRegex(ValueError, "path_invalid"):
            install_verified_skill(
                unsafe, owner_id="owner-123", confirm=True,
                verify_owner_approval=self.approval, directory=self.root,
            )
        self.assertEqual(self.calls, [])
        self.assertFalse(self.root.exists())


if __name__ == "__main__":
    unittest.main()
