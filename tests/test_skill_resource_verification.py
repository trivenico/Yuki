import hashlib
import unittest
from dataclasses import replace

from core.skill_resource_preview import preview_skill_tree
from core.skill_resource_verification import verify_skill_tree_blobs


COMMIT = "b" * 40


def git_blob_sha(content):
    return hashlib.sha1(b"blob " + str(len(content)).encode("ascii") + b"\0" + content).hexdigest()


def entry(path, content):
    return {
        "path": path, "mode": "100644", "type": "blob",
        "sha": git_blob_sha(content), "size": len(content),
    }


class SkillResourceVerificationTests(unittest.TestCase):
    def setUp(self):
        self.manifest = (
            b"---\n"
            b"name: research\n"
            b"description: Research skill\n"
            b"---\n"
            b"Use the provided sources to answer the research question.\n"
        )
        self.reference = b"Trusted reference material.\n"
        self.entries = [
            entry("skills/research/SKILL.md", self.manifest),
            entry("skills/research/references/source.md", self.reference),
        ]
        self.preview = preview_skill_tree(
            self.entries, repository="example/skills", commit=COMMIT,
            skill_path="skills/research", tree_complete=True,
        )
        self.blobs = {
            "SKILL.md": self.manifest,
            "references/source.md": self.reference,
        }

    def test_verifies_exact_blob_bytes_and_parses_manifest(self):
        verified = verify_skill_tree_blobs(self.preview, self.blobs)
        self.assertEqual(verified.repository, "example/skills")
        self.assertEqual(verified.commit, COMMIT)
        self.assertEqual(verified.total_bytes, len(self.manifest) + len(self.reference))
        self.assertEqual([item.path for item in verified.resources],
                         ["SKILL.md", "references/source.md"])

    def test_rejects_missing_or_extra_resources(self):
        with self.assertRaisesRegex(ValueError, "resource_set_mismatch"):
            verify_skill_tree_blobs(self.preview, {"SKILL.md": self.manifest})
        with self.assertRaisesRegex(ValueError, "resource_set_mismatch"):
            verify_skill_tree_blobs(
                self.preview,
                {**self.blobs, "unlisted.txt": b"extra"},
            )

    def test_rejects_size_and_digest_mismatch(self):
        with self.assertRaisesRegex(ValueError, "size_mismatch"):
            verify_skill_tree_blobs(
                self.preview,
                {**self.blobs, "references/source.md": b"short"},
            )
        with self.assertRaisesRegex(ValueError, "digest_mismatch"):
            changed = b"X" + self.reference[1:]
            self.assertEqual(len(changed), len(self.reference))
            verify_skill_tree_blobs(
                self.preview,
                {**self.blobs, "references/source.md": changed},
            )

    def test_rejects_invalid_skill_markdown_after_blob_verification(self):
        bad = b"not a skill manifest"
        entries = [
            entry("skills/research/SKILL.md", bad),
        ]
        preview = preview_skill_tree(
            entries, repository="example/skills", commit=COMMIT,
            skill_path="skills/research", tree_complete=True,
        )
        with self.assertRaisesRegex(ValueError, "SKILL.md"):
            verify_skill_tree_blobs(preview, {"SKILL.md": bad})


    def test_rejects_preview_with_unsupported_resources(self):
        unsupported = {
            "path": "skills/research/run.sh", "mode": "100755",
            "type": "blob", "sha": git_blob_sha(b"echo unsafe"),
            "size": len(b"echo unsafe"),
        }
        preview = preview_skill_tree(
            self.entries + [unsupported], repository="example/skills",
            commit=COMMIT, skill_path="skills/research", tree_complete=True,
        )
        with self.assertRaisesRegex(ValueError, "unsupported_resources"):
            verify_skill_tree_blobs(preview, self.blobs)

    def test_rejects_manually_constructed_or_incomplete_preview(self):
        incomplete = replace(self.preview, tree_complete=False)
        with self.assertRaisesRegex(ValueError, "preview_incomplete"):
            verify_skill_tree_blobs(incomplete, self.blobs)

    def test_requires_byte_values(self):
        with self.assertRaisesRegex(TypeError, "must_be_bytes"):
            verify_skill_tree_blobs(
                self.preview,
                {**self.blobs, "references/source.md": "not bytes"},
            )


if __name__ == "__main__":
    unittest.main()
