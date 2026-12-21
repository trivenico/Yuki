import os
import tempfile
import unittest
from pathlib import Path

from core.installed_skill_registry import (
    get_installed_skill, list_installed_skills, uninstall_skill,
)
from core.verified_skill_installer import install_verified_skill
import hashlib

from core.skill_resource_preview import SkillResource, SkillTreePreview
from core.skill_resource_verification import verify_skill_tree_blobs


def make_verified_tree():
    manifest = b"---\nname: test-research\ndescription: Research guidance\n---\nUse reliable sources.\n"
    extra = b"Keep notes in a structured format.\n"
    def blob_sha(content):
        return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
    preview = SkillTreePreview(
        repository="example/skills", commit="a" * 40,
        skill_path="skills/research",
        resources=(
            SkillResource("SKILL.md", blob_sha(manifest), len(manifest), "md"),
            SkillResource("references/notes.md", blob_sha(extra), len(extra), "md"),
        ), unsupported=(), total_bytes=len(manifest) + len(extra), tree_complete=True,
    )
    return verify_skill_tree_blobs(preview, {
        "SKILL.md": manifest, "references/notes.md": extra,
    })


class InstalledSkillRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "installed"
        self.owner = "owner-123"
        self.tree = make_verified_tree()
        self.installed = install_verified_skill(
            self.tree, owner_id=self.owner, confirm=True,
            verify_owner_approval=lambda **_kwargs: True,
            directory=self.root,
        )

    def test_lists_and_gets_only_owner_bound_verified_install(self):
        records = list_installed_skills(self.root, owner_id=self.owner)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].install_id, self.installed.install_id)
        self.assertEqual(records[0].repository, "example/skills")
        self.assertEqual(
            get_installed_skill(
                self.root, owner_id=self.owner,
                install_id=self.installed.install_id,
            ),
            records[0],
        )

    def test_other_owner_cannot_inspect_installed_skill(self):
        with self.assertRaisesRegex(ValueError, "inventory_invalid"):
            list_installed_skills(self.root, owner_id="other-owner")
        with self.assertRaisesRegex(ValueError, "owner_or_state_mismatch"):
            get_installed_skill(
                self.root, owner_id="other-owner",
                install_id=self.installed.install_id,
            )

    def test_detects_modified_resource_and_unexpected_file(self):
        manifest = self.installed.directory / "SKILL.md"
        manifest.write_bytes(manifest.read_bytes() + b"tampered")
        with self.assertRaisesRegex(ValueError, "integrity_failed"):
            get_installed_skill(
                self.root, owner_id=self.owner,
                install_id=self.installed.install_id,
            )
        manifest.write_bytes(next(r.content for r in self.tree.resources if r.path == "SKILL.md"))
        (self.installed.directory / "unexpected.txt").write_text("unexpected")
        with self.assertRaisesRegex(ValueError, "resource_set_mismatch"):
            get_installed_skill(
                self.root, owner_id=self.owner,
                install_id=self.installed.install_id,
            )

    def test_rejects_ambiguous_or_non_finite_provenance_json(self):
        provenance = self.installed.directory / "YUKI_PROVENANCE.json"
        original = provenance.read_text(encoding="utf-8")
        malformed_variants = (
            original.replace('"schema_version": 1', '"schema_version": 1, "schema_version": 1', 1),
            original.replace('"schema_version": 1', '"schema_version": NaN', 1),
            original.replace('"schema_version": 1', '"schema_version": 1e999', 1),
        )
        # Guard the fixture itself: a changed provenance schema must not turn
        # these corruption cases into no-op writes that falsely pass.
        for malformed in malformed_variants:
            with self.subTest(provenance=malformed[:100]):
                self.assertNotEqual(malformed, original)
                provenance.write_text(malformed, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "provenance_invalid"):
                    get_installed_skill(
                        self.root, owner_id=self.owner,
                        install_id=self.installed.install_id,
                    )
        provenance.write_text(original, encoding="utf-8")

    def test_rejects_boolean_provenance_schema_version(self):
        provenance = self.installed.directory / "YUKI_PROVENANCE.json"
        original = provenance.read_text(encoding="utf-8")
        malformed = original.replace('"schema_version": 1', '"schema_version": true', 1)
        self.assertNotEqual(malformed, original)
        provenance.write_text(malformed, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "provenance_owner_or_state_mismatch"):
            get_installed_skill(
                self.root, owner_id=self.owner,
                install_id=self.installed.install_id,
            )

    def test_rejects_hard_linked_installed_resource(self):
        resource = self.installed.directory / "references" / "notes.md"
        external_link = Path(self.temp.name) / "external-notes.md"
        try:
            os.link(resource, external_link)
            resource.unlink()
            os.link(external_link, resource)
        except (OSError, NotImplementedError):
            self.skipTest("hard links unavailable")
        with self.assertRaisesRegex(ValueError, "resource_hardlink_or_special_file"):
            get_installed_skill(
                self.root, owner_id=self.owner,
                install_id=self.installed.install_id,
            )

    def test_inventory_bounds_unexpected_directory_entries(self):
        for index in range(2200):
            (self.installed.directory / f"unexpected-{index}").mkdir()
        with self.assertRaisesRegex(ValueError, "inventory_invalid"):
            list_installed_skills(self.root, owner_id=self.owner)

    def test_rejects_symlinked_parent_directory_before_reading_resource(self):
        references = self.installed.directory / "references"
        moved = self.installed.directory / "references-moved"
        references.rename(moved)
        try:
            references.symlink_to(moved, target_is_directory=True)
        except (OSError, NotImplementedError):
            moved.rename(references)
            self.skipTest("directory symlinks unavailable")
        with self.assertRaisesRegex(ValueError, "resource_missing_or_unsafe"):
            get_installed_skill(
                self.root, owner_id=self.owner,
                install_id=self.installed.install_id,
            )

    def test_uninstall_rejects_missing_owner_and_malformed_id(self):
        with self.assertRaisesRegex(ValueError, "owner_required"):
            uninstall_skill(
                self.root, owner_id="", install_id=self.installed.install_id,
                confirmed=True,
            )
        with self.assertRaisesRegex(ValueError, "id_invalid"):
            uninstall_skill(
                self.root, owner_id=self.owner, install_id="../escape",
                confirmed=True,
            )

    def test_removal_requires_confirmation_and_removes_exact_verified_version(self):
        with self.assertRaisesRegex(PermissionError, "confirmation_required"):
            uninstall_skill(
                self.root, owner_id=self.owner,
                install_id=self.installed.install_id, confirmed=False,
            )
        removed = uninstall_skill(
            self.root, owner_id=self.owner,
            install_id=self.installed.install_id, confirmed=True,
        )
        self.assertEqual(removed.install_id, self.installed.install_id)
        self.assertFalse(self.installed.directory.exists())
        self.assertEqual(list_installed_skills(self.root, owner_id=self.owner), ())

    def test_rejects_invalid_install_id_and_symlinked_resource(self):
        with self.assertRaisesRegex(ValueError, "id_invalid"):
            get_installed_skill(self.root, owner_id=self.owner, install_id="../escape")
        resource = self.installed.directory / "references" / "notes.md"
        moved = resource.with_suffix(".bak")
        resource.rename(moved)
        try:
            resource.symlink_to(moved)
        except (OSError, NotImplementedError):
            moved.rename(resource)
            self.skipTest("symlinks unavailable")
        with self.assertRaisesRegex(ValueError, "resource_missing_or_unsafe"):
            get_installed_skill(
                self.root, owner_id=self.owner,
                install_id=self.installed.install_id,
            )


if __name__ == "__main__":
    unittest.main()
