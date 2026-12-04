import hashlib
import unittest
from contextlib import contextmanager
from types import SimpleNamespace

from knowledge.posix_source_verifier import PosixKnowledgeSourceVerifier
from knowledge.sqlite_generation_repository import canonical_posix_file_identity


class FakeAuthorizer:
    def __init__(self, *, deny=False):
        self.calls = []
        self.deny = deny

    def authorize(self, **kwargs):
        self.calls.append(kwargs)
        if self.deny:
            raise PermissionError("revoked")
        return SimpleNamespace(
            workspace_id=kwargs["workspace_id"],
            resource_id=kwargs["resource_id"],
            action=kwargs["action"],
            policy_revision=kwargs["policy_revision"],
        )


class PosixKnowledgeSourceVerifierTests(unittest.TestCase):
    def setUp(self):
        self.content = b"source bytes for verifier"
        self.identity = SimpleNamespace(
            device=2, inode=10, link_count=1, size=len(self.content),
            mtime_ns=20, ctime_ns=30,
        )
        self.identity_text = canonical_posix_file_identity(self.identity)
        self.authorizer = FakeAuthorizer()
        self.reader_calls = []

        def factory(workspace_id, *, authorize):
            @contextmanager
            def reader_context():
                class Reader:
                    def read(inner_self, path):
                        self.reader_calls.append((workspace_id, path))
                        self.assertTrue(authorize(path, self.identity, "before_read"))
                        self.assertTrue(authorize(path, self.identity, "after_read"))
                        return SimpleNamespace(
                            relative_path=path,
                            identity=self.identity,
                            byte_count=len(self.content),
                            content=self.content,
                            sha256=hashlib.sha256(self.content).hexdigest(),
                        )
                yield Reader()
            return reader_context()

        self.verifier = PosixKnowledgeSourceVerifier(
            reader_factory=factory,
            authorizer=self.authorizer,
            policy_revision_resolver=lambda workspace, source: "policy-7",
        )

    def test_verifies_identity_digest_and_fresh_auth_before_and_after_read(self):
        digest = hashlib.sha256(self.content).hexdigest()
        self.assertTrue(self.verifier(
            "live-session", "workspace-a", "source-a", "docs/a.md",
            self.identity_text, digest, action="knowledge:ingest",
        ))
        self.assertEqual(len(self.authorizer.calls), 2)
        self.assertEqual(self.reader_calls, [("workspace-a", "docs/a.md")])
        self.assertTrue(all(call["action"] == "knowledge:ingest" for call in self.authorizer.calls))
        self.authorizer.calls.clear()
        self.assertTrue(self.verifier(
            "live-session", "workspace-a", "source-a", "docs/a.md",
            self.identity_text, digest, action="knowledge:read",
        ))
        self.assertTrue(all(call["action"] == "knowledge:read" for call in self.authorizer.calls))
        self.assertTrue(all(call["policy_revision"] == "policy-7" for call in self.authorizer.calls))

    def test_policy_revision_change_during_read_fails_closed(self):
        revisions = iter(("policy-7", "policy-8"))
        verifier = PosixKnowledgeSourceVerifier(
            reader_factory=self.verifier._reader_factory,
            authorizer=self.authorizer,
            policy_revision_resolver=lambda workspace, source: next(revisions),
        )
        digest = hashlib.sha256(self.content).hexdigest()
        self.assertFalse(verifier(
            "live-session", "workspace-a", "source-a", "docs/a.md",
            self.identity_text, digest, action="knowledge:ingest",
        ))
        # The second authorization is never attempted with a different policy.
        self.assertEqual(
            [call["policy_revision"] for call in self.authorizer.calls],
            ["policy-7"],
        )

    def test_policy_revision_is_resolved_at_both_read_boundaries_when_stable(self):
        revisions = iter(("policy-7", "policy-7"))
        verifier = PosixKnowledgeSourceVerifier(
            reader_factory=self.verifier._reader_factory,
            authorizer=self.authorizer,
            policy_revision_resolver=lambda workspace, source: next(revisions),
        )
        digest = hashlib.sha256(self.content).hexdigest()
        self.assertTrue(verifier(
            "live-session", "workspace-a", "source-a", "docs/a.md",
            self.identity_text, digest, action="knowledge:ingest",
        ))
        self.assertEqual(
            [call["policy_revision"] for call in self.authorizer.calls],
            ["policy-7", "policy-7"],
        )

    def test_denied_fresh_session_fails_closed(self):
        self.authorizer.deny = True
        self.assertFalse(self.verifier(
            "revoked-session", "workspace-a", "source-a", "docs/a.md",
            self.identity_text, hashlib.sha256(self.content).hexdigest(), action="knowledge:ingest",
        ))

    def test_unsupported_verification_action_is_rejected(self):
        with self.assertRaisesRegex(Exception, "unsupported_source_verification_action"):
            self.verifier(
                "live-session", "workspace-a", "source-a", "docs/a.md",
                self.identity_text, hashlib.sha256(self.content).hexdigest(),
                action="knowledge:admin",
            )

    def test_wrong_digest_fails_closed(self):
        self.assertFalse(self.verifier(
            "live-session", "workspace-a", "source-a", "docs/a.md",
            self.identity_text, "0" * 64, action="knowledge:ingest",
        ))

    def test_noncanonical_or_unsupported_identity_is_rejected(self):
        with self.assertRaises(Exception):
            self.verifier(
                "live-session", "workspace-a", "source-a", "docs/a.md",
                '{"kind":"windows-file-id-v1"}', hashlib.sha256(self.content).hexdigest(), action="knowledge:ingest",
            )

    def test_identity_change_during_reader_callback_fails_closed(self):
        other = SimpleNamespace(
            device=2, inode=11, link_count=1, size=len(self.content),
            mtime_ns=20, ctime_ns=30,
        )
        def factory(workspace_id, *, authorize):
            @contextmanager
            def reader_context():
                class Reader:
                    def read(inner_self, path):
                        self.assertFalse(authorize(path, other, "before_read"))
                        raise PermissionError("identity changed")
                yield Reader()
            return reader_context()
        verifier = PosixKnowledgeSourceVerifier(
            reader_factory=factory,
            authorizer=self.authorizer,
            policy_revision_resolver=lambda workspace, source: "policy-7",
        )
        self.assertFalse(verifier(
            "live-session", "workspace-a", "source-a", "docs/a.md",
            self.identity_text, hashlib.sha256(self.content).hexdigest(), action="knowledge:ingest",
        ))


if __name__ == "__main__":
    unittest.main()
