import unittest

from core.skill_resource_preview import preview_skill_tree


SHA = "a" * 40
COMMIT = "b" * 40


def blob(path, *, size=10, sha=SHA, mode="100644"):
    return {"path": path, "mode": mode, "type": "blob", "sha": sha, "size": size}


class SkillResourcePreviewTests(unittest.TestCase):
    def preview(self, entries):
        return preview_skill_tree(
            entries, repository="example/skills", commit=COMMIT,
            skill_path="skills/research", tree_complete=True,
        )

    def test_previews_complete_supported_resource_tree_without_enabling_execution(self):
        result = self.preview([
            {"path": "skills/research", "mode": "040000", "type": "tree", "sha": SHA},
            blob("skills/research/SKILL.md", size=100),
            blob("skills/research/references/guide.md", size=200, sha="c" * 40),
            blob("skills/research/data/examples.json", size=300, sha="d" * 40),
            blob("skills/other/SKILL.md"),
        ])
        value = result.to_dict()
        self.assertEqual(value["file_count"], 3)
        self.assertEqual(value["total_bytes"], 600)
        self.assertTrue(value["installable"])
        self.assertFalse(value["execution_enabled"])
        self.assertEqual(
            [item["path"] for item in value["resources"]],
            ["data/examples.json", "references/guide.md", "SKILL.md"],
        )

    def test_rejects_truncated_or_unverified_repository_tree_listing(self):
        with self.assertRaisesRegex(ValueError, "listing_must_be_complete"):
            preview_skill_tree(
                [blob("skills/research/SKILL.md")],
                repository="example/skills", commit=COMMIT,
                skill_path="skills/research", tree_complete=False,
            )

    def test_requires_immutable_commit_and_explicit_skill_path(self):
        with self.assertRaisesRegex(ValueError, "immutable_sha"):
            preview_skill_tree(
                [blob("skills/research/SKILL.md")],
                repository="example/skills", commit="main",
                skill_path="skills/research", tree_complete=True,
            )
        with self.assertRaisesRegex(ValueError, "immutable_sha"):
            preview_skill_tree(
                [blob("skills/research/SKILL.md")],
                repository="example/skills", commit="a" * 41,
                skill_path="skills/research", tree_complete=True,
            )
        with self.assertRaisesRegex(ValueError, "traversal"):
            self.preview([blob("skills/research/../other/SKILL.md")])

    def test_rejects_windows_reserved_names_and_alternate_data_stream_paths(self):
        for path in (
            "skills/research/CON.txt",
            "skills/research/note:secret.md",
            "skills/research/trailing-dot./file.md",
        ):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "not_portable"):
                self.preview([blob("skills/research/SKILL.md"), blob(path)])

    def test_rejects_symlink_submodule_and_executable_resources(self):
        with self.assertRaisesRegex(ValueError, "symlink_or_submodule"):
            self.preview([
                {"path": "skills/research/SKILL.md", "mode": "120000",
                 "type": "blob", "sha": SHA, "size": 10},
            ])
        with self.assertRaisesRegex(ValueError, "symlink_or_submodule"):
            self.preview([
                {"path": "skills/research/SKILL.md", "mode": "160000",
                 "type": "commit", "sha": SHA},
            ])
        result = self.preview([
            blob("skills/research/SKILL.md"),
            blob("skills/research/run.sh", mode="100755"),
        ])
        self.assertFalse(result.to_dict()["installable"])
        self.assertIn("run.sh (executable file)", result.to_dict()["unsupported"])

    def test_rejects_malformed_directory_tree_metadata(self):
        with self.assertRaisesRegex(ValueError, "directory_mode_invalid"):
            self.preview([
                blob("skills/research/SKILL.md"),
                {"path": "skills/research/references", "mode": "100644",
                 "type": "tree", "sha": SHA},
            ])
        with self.assertRaisesRegex(ValueError, "directory_sha_invalid"):
            self.preview([
                blob("skills/research/SKILL.md"),
                {"path": "skills/research/references", "mode": "040000",
                 "type": "tree", "sha": "not-a-git-object-id"},
            ])

    def test_rejects_case_collisions_and_missing_manifest(self):
        with self.assertRaisesRegex(ValueError, "case_collision"):
            self.preview([
                blob("skills/research/SKILL.md"),
                blob("skills/research/skill.md"),
            ])
        with self.assertRaisesRegex(ValueError, "missing_SKILL_md"):
            self.preview([blob("skills/research/README.md")])

    def test_enforces_file_and_aggregate_size_limits(self):
        with self.assertRaisesRegex(ValueError, "file_size_limit"):
            self.preview([
                blob("skills/research/SKILL.md", size=256 * 1024 + 1),
            ])
        with self.assertRaisesRegex(ValueError, "total_size_limit"):
            self.preview([
                blob("skills/research/SKILL.md", size=200 * 1024),
                blob("skills/research/a.md", size=200 * 1024),
                blob("skills/research/b.md", size=200 * 1024),
                blob("skills/research/c.md", size=200 * 1024),
                blob("skills/research/d.md", size=200 * 1024),
                blob("skills/research/e.md", size=100 * 1024),
            ])

    def test_reports_unsupported_regular_resources_without_installing_them(self):
        result = self.preview([
            blob("skills/research/SKILL.md"),
            blob("skills/research/bin/model.bin", size=64),
        ])
        self.assertFalse(result.to_dict()["installable"])
        self.assertEqual(
            result.to_dict()["unsupported"],
            ["bin/model.bin (unsupported resource type)"],
        )

    def test_reports_known_runtime_and_dependency_manifests_as_incomplete(self):
        manifest_paths = (
            "requirements.txt",
            "requirements-dev.txt",
            "pyproject.toml",
            "package.json",
            "pnpm-lock.yaml",
            "Cargo.toml",
            "go.mod",
            "Gemfile",
            "composer.json",
            "Dockerfile",
            "build.gradle.kts",
            ".python-version",
            "requirements.in",
            "constraints-prod.txt",
            "environment-gpu.yaml",
            "pixi.toml",
            "flake.nix",
            ".nvmrc",
            ".ruby-version",
            ".rust-toolchain.toml",
            ".npmrc",
            ".yarnrc.yml",
            "deno.json",
            "package.swift",
            "CMakeLists.txt",
            "Taskfile.yml",
            "wrangler.toml",
        )
        for path in manifest_paths:
            with self.subTest(path=path):
                result = self.preview([
                    blob("skills/research/SKILL.md"),
                    blob("skills/research/" + path),
                ])
                value = result.to_dict()
                self.assertFalse(value["installable"])
                self.assertEqual(value["resources"], [
                    {"path": "SKILL.md", "sha": SHA, "size": 10, "resource_type": "md"}
                ])
                self.assertIn(
                    "runtime/dependency manifest",
                    value["unsupported"][0],
                )
                self.assertIn("not installed or executed", value["unsupported"][0])

    def test_rejects_excessive_tree_depth_and_file_count(self):
        deep = "skills/research/" + "/".join(["d"] * 16) + "/x.md"
        with self.assertRaisesRegex(ValueError, "depth_limit"):
            self.preview([blob("skills/research/SKILL.md"), blob(deep)])
        many = [blob("skills/research/SKILL.md")]
        many.extend(blob(f"skills/research/{i}.md") for i in range(128))
        with self.assertRaisesRegex(ValueError, "file_count_limit"):
            self.preview(many)


if __name__ == "__main__":
    unittest.main()
