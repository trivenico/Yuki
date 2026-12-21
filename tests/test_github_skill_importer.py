import base64
import hashlib
import unittest

from core.github_skill_importer import fetch_pinned_skill
from yuki_cli import build_parser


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


def response_map(*, mode="100644", commit=COMMIT, truncated=False, blob_sha=BLOB):
    return {
        f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/commits/{COMMIT}": {
            "sha": commit, "commit": {"tree": {"sha": TREE}},
        },
        f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/trees/{TREE}?recursive=1": {
            "truncated": truncated,
            "tree": [{"path": PATH, "type": "blob", "mode": mode,
                      "sha": blob_sha, "size": len(RAW)}],
        },
        f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/git/blobs/{BLOB}": {
            "sha": BLOB, "encoding": "base64", "size": len(RAW),
            "content": base64.b64encode(RAW).decode("ascii"),
        },
    }


class PinnedGitHubSkillImporterTests(unittest.TestCase):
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
        def fetch(url):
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


if __name__ == "__main__":
    unittest.main()
