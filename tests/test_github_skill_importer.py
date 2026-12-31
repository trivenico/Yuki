import base64
import hashlib
import unittest
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from core.github_skill_importer import _fetch_verified_blob, fetch_pinned_skill
from yuki_cli import build_parser, run_cli
from core.external_skill_catalog import ExternalSkillCatalog
from core.local_owner_identity import load_or_create_local_owner_id


OWNER = "example"
REPOSITORY = "skills"
COMMIT = "a" * 40
TREE = "b" * 40
PATH = "skills/research/SKILL.md"
RAW = (
    b"---\nname: research-helper\ndescription: Research helper\n"
    b"license: MIT\n---\nUse reliable sources and cite them.\n"
)
BLOB = hashlib.sha1(b"blob " + str(len(RAW)).encode() + b"\0" + RAW).hexdigest()


def response_map(*, mode="100644", commit=COMMIT, truncated=False, blob_sha=BLOB, extra_entries=None):
    return {
        f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/commits/{COMMIT}": {
            "sha": commit, "commit": {"tree": {"sha": TREE}},
        },
        f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/trees/{TREE}?recursive=1": {
            "truncated": truncated,
            "tree": ([{"path": PATH, "type": "blob", "mode": mode,
                      "sha": blob_sha, "size": len(RAW)}] + list(extra_entries or [])),
        },
        f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/blobs/{BLOB}": {
            "sha": BLOB, "encoding": "base64", "size": len(RAW),
            "content": base64.b64encode(RAW).decode("ascii"),
        },
    }


class PinnedGitHubSkillImporterTests(unittest.TestCase):
    def test_dependency_blob_verifier_rejects_digest_mismatch(self):
        raw = b"pinned dependency bytes"
        sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        response = {
            "sha": sha, "encoding": "base64", "size": len(raw),
            "content": base64.b64encode(raw).decode("ascii"),
        }
        verified = _fetch_verified_blob(
            lambda _url: response, "https://api.github.com/repos/example/skills",
            sha, len(raw), max_bytes=1024,
        )
        self.assertEqual(verified, raw)
        tampered = dict(response)
        tampered["content"] = base64.b64encode(b"tampered bytes").decode("ascii")
        with self.assertRaisesRegex(ValueError, "digest_mismatch"):
            _fetch_verified_blob(
                lambda _url: tampered, "https://api.github.com/repos/example/skills",
                sha, len(raw), max_bytes=1024,
            )

    def test_dependency_blob_verifier_rejects_declared_size_mismatch(self):
        raw = b"pinned dependency bytes"
        sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        response = {
            "sha": sha, "encoding": "base64", "size": len(raw) + 1,
            "content": base64.b64encode(raw).decode("ascii"),
        }
        with self.assertRaisesRegex(ValueError, "metadata_mismatch"):
            _fetch_verified_blob(
                lambda _url: response, "https://api.github.com/repos/example/skills",
                sha, len(raw), max_bytes=1024,
            )

    def test_cli_exposes_import_under_external_skill_lifecycle(self):
        args = build_parser().parse_args([
            "skills", "external", "add", "example/skills",
            "--path", PATH, "--commit", COMMIT, "--id", "owner.research",
        ])
        self.assertEqual(args.command, "skills")
        self.assertEqual(args.skill_command, "external")
        self.assertEqual(args.external_command, "add")
        self.assertEqual(args.repository, "example/skills")
        self.assertEqual(args.source_path, PATH)
        self.assertEqual(args.commit, COMMIT)
        self.assertEqual(args.skill_id, "owner.research")

    def test_cli_accepts_pinned_github_skill_updates_without_a_local_file(self):
        args = build_parser().parse_args([
            "skills", "external", "update", "--id", "owner.research",
            "--repository", "example/skills", "--source-path", PATH, "--commit", COMMIT,
        ])
        self.assertEqual(args.external_command, "update")
        self.assertIsNone(args.source_file)
        self.assertEqual(args.repository, "example/skills")
        self.assertEqual(args.source_path, PATH)
        self.assertEqual(args.commit, COMMIT)

    def test_cli_preserves_local_file_skill_update_form(self):
        args = build_parser().parse_args([
            "skills", "external", "update", "SKILL.md", "--id", "owner.research",
            "--repository", "example/skills", "--source-path", PATH,
            "--commit", COMMIT, "--license", "MIT",
        ])
        self.assertEqual(args.source_file, "SKILL.md")
        self.assertEqual(args.license_id, "MIT")

    def fetcher(self, values):
        self.fetch_calls = []
        def fetch(url):
            self.fetch_calls.append(url)
            if url not in values:
                raise AssertionError(f"unexpected URL: {url}")
            return values[url]
        return fetch

    def test_fetches_exact_pinned_regular_skill_blob_and_verifies_git_digest(self):
        result, raw = fetch_pinned_skill(
            OWNER, REPOSITORY, COMMIT, PATH,
            fetch_json=self.fetcher(response_map()),
        )
        self.assertEqual(raw, RAW)
        self.assertEqual(result["pack"]["name"], "research-helper")
        self.assertEqual(result["repository"], "example/skills")
        self.assertEqual(result["commit"], COMMIT)
        self.assertEqual(result["blob_sha"], BLOB)
        self.assertEqual(result["verification"], "github_api_pinned_git_object")

    def test_inspects_pinned_dependency_manifests_and_executable_entries(self):
        requirements = b"requests==2.0"
        nested = b"PyYAML>=6.0"
        req_sha = hashlib.sha1(b"blob " + str(len(requirements)).encode() + b"\0" + requirements).hexdigest()
        nested_sha = hashlib.sha1(b"blob " + str(len(nested)).encode() + b"\0" + nested).hexdigest()
        extras = [
            {"path": "skills/research/requirements.txt", "type": "blob", "mode": "100644", "sha": req_sha, "size": len(requirements)},
            {"path": "skills/research/scripts/run.sh", "type": "blob", "mode": "100755", "sha": "d" * 40, "size": 12},
            {"path": "skills/research/vendor/requirements-dev.txt", "type": "blob", "mode": "100644", "sha": nested_sha, "size": len(nested)},
            {"path": "skills/research/vendor/bin/tool", "type": "blob", "mode": "120000", "sha": "a" * 40, "size": 12},
            {"path": "skills/other/pyproject.toml", "type": "blob", "mode": "100644", "sha": "e" * 40, "size": 12},
        ]
        values = response_map(extra_entries=extras)
        for sha, raw in ((req_sha, requirements), (nested_sha, nested)):
            values[f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/blobs/{sha}"] = {
                "sha": sha, "encoding": "base64", "size": len(raw),
                "content": base64.b64encode(raw).decode("ascii"),
            }
        fetch = self.fetcher(values)
        result, _raw = fetch_pinned_skill(OWNER, REPOSITORY, COMMIT, PATH, fetch_json=fetch)
        inventory = result["dependency_manifest_inventory"]
        self.assertEqual(inventory["status"], "partial")
        self.assertEqual(inventory["paths"], [
            "skills/research/requirements.txt",
            "skills/research/vendor/requirements-dev.txt",
        ])
        declarations = inventory["assessment"]["declarations"]
        self.assertEqual([item["name"] for item in declarations], ["requests", "PyYAML"])
        self.assertTrue(all(item["blob_sha"] in {req_sha, nested_sha} for item in declarations))
        self.assertIn("skills/research/scripts/run.sh", result["unsupported_tree_entries"])
        self.assertIn("skills/research/vendor/bin/tool", result["unsupported_tree_entries"])
        self.assertNotIn("skills/other/pyproject.toml", inventory["paths"])
        self.assertIn(f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/blobs/{req_sha}", self.fetch_calls)
        self.assertIn(f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/blobs/{nested_sha}", self.fetch_calls)

    def test_dependency_inventory_fetches_only_regular_manifest_blobs(self):
        raw = b'[project]\\ndependencies = ["requests>=2"]\\n'
        sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\\0" + raw).hexdigest()
        extras = [
            {"path": "skills/research/vendor/requirements.txt", "type": "tree", "mode": "040000"},
            {"path": "skills/research/scripts/requirements-dev.txt", "type": "blob", "mode": "100755", "sha": "d" * 40, "size": 12},
            {"path": "skills/research/pyproject.toml", "type": "blob", "mode": "100644", "sha": sha, "size": len(raw)},
        ]
        values = response_map(extra_entries=extras)
        values[f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/blobs/{sha}"] = {
            "sha": sha, "encoding": "base64", "size": len(raw),
            "content": base64.b64encode(raw).decode("ascii"),
        }
        fetch = self.fetcher(values)
        result, _raw = fetch_pinned_skill(
            OWNER, REPOSITORY, COMMIT, PATH, fetch_json=fetch,
        )
        inventory = result["dependency_manifest_inventory"]
        self.assertEqual(inventory["paths"], ["skills/research/pyproject.toml"])
        self.assertEqual(inventory["status"], "partial")
        self.assertEqual(inventory["assessment"]["declarations"][0]["name"], "requests")
        self.assertIn(
            "skills/research/scripts/requirements-dev.txt",
            result["unsupported_tree_entries"],
        )
        self.assertIn(f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/blobs/{sha}", fetch.calls)

    def test_rejects_branch_names_and_noncanonical_paths_before_network(self):
        fetch = lambda _url: self.fail("network must not be called")
        for commit in ("main", "a" * 39, "A" * 40):
            with self.subTest(commit=commit), self.assertRaises(ValueError):
                fetch_pinned_skill(OWNER, REPOSITORY, commit, PATH, fetch_json=fetch)
        for path in ("../SKILL.md", "/SKILL.md", "skills\\SKILL.md",
                     "skills/./SKILL.md", "skills/README.md"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                fetch_pinned_skill(OWNER, REPOSITORY, COMMIT, path, fetch_json=fetch)

    def test_rejects_commit_identity_mismatch(self):
        values = response_map()
        values[next(iter(values))] = {"sha": "c" * 40, "commit": {"tree": {"sha": TREE}}}
        with self.assertRaisesRegex(ValueError, "commit_identity"):
            fetch_pinned_skill(OWNER, REPOSITORY, COMMIT, PATH,
                               fetch_json=self.fetcher(values))

    def test_rejects_symlink_or_executable_tree_entries(self):
        for mode in ("120000", "100755"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "non_executable"):
                fetch_pinned_skill(OWNER, REPOSITORY, COMMIT, PATH,
                                   fetch_json=self.fetcher(response_map(mode=mode)))

    def test_rejects_truncated_tree(self):
        with self.assertRaisesRegex(ValueError, "truncated"):
            fetch_pinned_skill(OWNER, REPOSITORY, COMMIT, PATH,
                               fetch_json=self.fetcher(response_map(truncated=True)))

    def test_rejects_blob_digest_mismatch(self):
        values = response_map()
        blob_url = f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/blobs/{BLOB}"
        tampered = RAW[:-1] + (b"X" if RAW[-1:] != b"X" else b"Y")
        values[blob_url]["content"] = base64.b64encode(tampered).decode("ascii")
        with self.assertRaisesRegex(ValueError, "digest_mismatch"):
            fetch_pinned_skill(OWNER, REPOSITORY, COMMIT, PATH,
                               fetch_json=self.fetcher(values))

    def test_rejects_blob_metadata_substitution(self):
        values = response_map()
        blob_url = f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/blobs/{BLOB}"
        values[blob_url]["sha"] = "c" * 40
        with self.assertRaisesRegex(ValueError, "metadata_mismatch"):
            fetch_pinned_skill(OWNER, REPOSITORY, COMMIT, PATH,
                               fetch_json=self.fetcher(values))


    def test_cli_pinned_github_update_replaces_source_and_returns_to_quarantine(self):
        updated_raw = (
            b"---\nname: research-helper\ndescription: Updated research helper\n"
            b"license: MIT\n---\nUse the revised research workflow.\n"
        )
        with tempfile.TemporaryDirectory(prefix="yuki-cli-skill-update-test-") as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir(mode=0o700)
            workspace.chmod(0o700)
            with patch.dict(os.environ, {"YUKI_HOME": str(root)}):
                actor = load_or_create_local_owner_id(workspace)
                catalog = ExternalSkillCatalog(root / "external_skill_catalog", owner_id=actor)
                initial = root / "initial.md"
                initial.write_bytes(RAW)
                catalog.stage(
                    initial, skill_id="owner.research", repository="example/skills",
                    source_path=PATH, commit="c" * 40, license_id="MIT", actor=actor,
                )
                provenance = {
                    "repository": "example/skills", "path": PATH,
                    "commit": "d" * 40, "blob_sha": "e" * 40,
                    "pack": {"license": "MIT"},
                }
                output = []
                with patch("yuki_cli._external_skill_owner", return_value=actor), patch(
                    "core.github_skill_importer.fetch_pinned_skill",
                    return_value=(provenance, updated_raw),
                ) as fetch:
                    status = run_cli(
                        [
                            "skills", "external", "update", "--id", "owner.research",
                            "--repository", "example/skills", "--source-path", PATH,
                            "--commit", "d" * 40,
                        ],
                        config_loader=lambda: {"workspace": str(workspace)},
                        input_fn=lambda _prompt: "yes",
                        output_fn=output.append,
                    )
                self.assertEqual(status, 0, output)
                fetch.assert_called_once_with("example", "skills", "d" * 40, PATH)
                updated = catalog.get("owner.research")
                self.assertEqual(updated["trust_state"], "quarantined")
                self.assertEqual(updated["source"]["commit"], "d" * 40)
                self.assertEqual(
                    updated["source"]["content_sha256"],
                    hashlib.sha256(updated_raw).hexdigest(),
                )
                self.assertEqual(len(updated["previous_versions"]), 1)
                self.assertIsNone(updated["review"])
                self.assertIn("updated", [event["action"] for event in updated["audit"]])


if __name__ == "__main__":
    unittest.main()
