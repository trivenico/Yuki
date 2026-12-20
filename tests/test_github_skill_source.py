import base64
import hashlib
import unittest

from core.github_skill_source import GitHubSkillAcquisitionError, GitHubSkillSource


COMMIT = "a" * 40


def blob(path, content):
    sha = hashlib.sha1(
        b"blob " + str(len(content)).encode("ascii") + b"\0" + content
    ).hexdigest()
    return {"path": path, "mode": "100644", "type": "blob", "sha": sha, "size": len(content)}


class GitHubSkillSourceTests(unittest.TestCase):
    def setUp(self):
        self.manifest = (
            b"---\nname: research\ndescription: Research sources\n---\n"
            b"Use trusted sources to answer the task.\n"
        )
        self.reference = b"Reference content.\n"
        self.entries = [
            blob("skills/research/SKILL.md", self.manifest),
            blob("skills/research/references/source.md", self.reference),
        ]
        self.tree_sha = "b" * 40
        self.responses = {
            f"https://api.github.com/repos/example/skills/commits/{COMMIT}": {
                "sha": COMMIT, "commit": {"tree": {"sha": self.tree_sha}},
            },
            f"https://api.github.com/repos/example/skills/git/trees/{self.tree_sha}?recursive=1": {
                "sha": self.tree_sha, "truncated": False, "tree": self.entries,
            },
        }
        for item, content in zip(self.entries, [self.manifest, self.reference]):
            self.responses[
                f"https://api.github.com/repos/example/skills/git/blobs/{item['sha']}"
            ] = {
                "sha": item["sha"], "encoding": "base64",
                "size": len(content), "content": base64.b64encode(content).decode("ascii"),
            }

    def source(self, mutate=None):
        responses = dict(self.responses)
        if mutate:
            mutate(responses)
        requested = []
        def get(url):
            requested.append(url)
            if url not in responses:
                raise AssertionError("unexpected URL")
            return responses[url]
        return GitHubSkillSource(get), requested

    def test_acquires_commit_pinned_complete_tree_and_verified_blobs(self):
        source, requested = self.source()
        preview, verified = source.acquire("example/skills", COMMIT, "skills/research")
        self.assertEqual(preview.commit, COMMIT)
        self.assertTrue(preview.tree_complete)
        self.assertEqual(verified.total_bytes, len(self.manifest) + len(self.reference))
        self.assertEqual(len(requested), 4)
        self.assertTrue(all(url.startswith("https://api.github.com/repos/example/skills/") for url in requested))

    def test_default_source_uses_bounded_github_transport(self):
        from core.github_https_transport import GitHubHTTPSJSONTransport
        source = GitHubSkillSource()
        self.assertIsInstance(source._request_json, GitHubHTTPSJSONTransport)

    def test_rejects_non_immutable_commit_and_repository_input(self):
        source, _ = self.source()
        with self.assertRaisesRegex(GitHubSkillAcquisitionError, "immutable_sha"):
            source.acquire("example/skills", "main", "skills/research")
        for repository in ("https://evil.invalid/example/skills", "../skills", "./skills"):
            with self.subTest(repository=repository), self.assertRaisesRegex(
                GitHubSkillAcquisitionError, "repository_invalid"
            ):
                source.acquire(repository, COMMIT, "skills/research")

    def test_rejects_commit_identity_mismatch(self):
        def mutate(responses):
            url = f"https://api.github.com/repos/example/skills/commits/{COMMIT}"
            responses[url] = {**responses[url], "sha": "c" * 40}
        source, _ = self.source(mutate)
        with self.assertRaisesRegex(GitHubSkillAcquisitionError, "commit_identity_mismatch"):
            source.acquire("example/skills", COMMIT, "skills/research")

    def test_rejects_truncated_or_wrong_tree(self):
        for change, expected in [
            ({"truncated": True}, "tree_truncated"),
            ({"sha": "c" * 40}, "tree_identity_mismatch"),
        ]:
            def mutate(responses, change=change):
                url = f"https://api.github.com/repos/example/skills/git/trees/{self.tree_sha}?recursive=1"
                responses[url] = {**responses[url], **change}
            source, _ = self.source(mutate)
            with self.assertRaisesRegex(GitHubSkillAcquisitionError, expected):
                source.acquire("example/skills", COMMIT, "skills/research")

    def test_accepts_github_base64_line_wrapping(self):
        item = next(entry for entry in self.entries if entry["path"].endswith("/SKILL.md"))
        url = f"https://api.github.com/repos/example/skills/git/blobs/{item['sha']}"
        def wrap(responses):
            encoded = responses[url]["content"]
            responses[url] = {**responses[url], "content": encoded[:12] + chr(10) + encoded[12:]}
        source, _ = self.source(wrap)
        _, verified = source.acquire("example/skills", COMMIT, "skills/research")
        manifest = next(resource for resource in verified.resources if resource.path == "SKILL.md")
        self.assertEqual(manifest.content, self.manifest)

    def test_rejects_blob_identity_and_content_corruption(self):
        item = self.entries[0]
        url = f"https://api.github.com/repos/example/skills/git/blobs/{item['sha']}"
        def mutate(responses):
            responses[url] = {**responses[url], "sha": "c" * 40}
        source, _ = self.source(mutate)
        with self.assertRaisesRegex(GitHubSkillAcquisitionError, "blob_identity_mismatch"):
            source.acquire("example/skills", COMMIT, "skills/research")

        def corrupt(responses):
            responses[url] = {**responses[url], "content": base64.b64encode(b"tampered").decode("ascii"), "size": len(b"tampered")}
        source, _ = self.source(corrupt)
        with self.assertRaisesRegex(GitHubSkillAcquisitionError, "blob_size_mismatch|blob_verification_failed"):
            source.acquire("example/skills", COMMIT, "skills/research")

    def test_unsupported_resources_return_metadata_only_compatibility_preview(self):
        unsupported_content = b"#!/bin/sh\\necho must-not-run\\n"
        unsupported_sha = hashlib.sha1(
            b"blob " + str(len(unsupported_content)).encode("ascii")
            + b"\\0" + unsupported_content
        ).hexdigest()
        unsupported_entry = {
            "path": "skills/research/run.sh", "mode": "100755",
            "type": "blob", "sha": unsupported_sha,
            "size": len(unsupported_content),
        }

        def mutate(responses):
            tree_url = (
                f"https://api.github.com/repos/example/skills/git/trees/"
                f"{self.tree_sha}?recursive=1"
            )
            responses[tree_url] = {
                **responses[tree_url],
                "tree": [*responses[tree_url]["tree"], unsupported_entry],
            }

        source, requested = self.source(mutate)
        with self.assertRaisesRegex(
            GitHubSkillAcquisitionError, "unsupported_resources"
        ) as raised:
            source.acquire("example/skills", COMMIT, "skills/research")

        preview = raised.exception.preview
        self.assertIsNotNone(preview)
        self.assertEqual(
            preview.unsupported, ("run.sh (executable file)",)
        )
        self.assertFalse(preview.to_dict()["installable"])
        self.assertFalse(any("/git/blobs/" in url for url in requested))

    def test_rejects_invalid_base64_and_untrusted_transport_errors(self):
        item = self.entries[0]
        url = f"https://api.github.com/repos/example/skills/git/blobs/{item['sha']}"
        def mutate(responses):
            responses[url] = {**responses[url], "content": "not base64!"}
        source, _ = self.source(mutate)
        with self.assertRaisesRegex(GitHubSkillAcquisitionError, "base64_invalid"):
            source.acquire("example/skills", COMMIT, "skills/research")

        source = GitHubSkillSource(lambda url: (_ for _ in ()).throw(RuntimeError("secret")))
        with self.assertRaisesRegex(GitHubSkillAcquisitionError, "transport_failed") as raised:
            source.acquire("example/skills", COMMIT, "skills/research")
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)


if __name__ == "__main__":
    unittest.main()
