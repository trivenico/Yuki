import tempfile
import unittest
from pathlib import Path

from core.skill_install_approval import LocalSkillInstallApprovalStore


OWNER = "local-owner-123456789012345678901234"
REPOSITORY = "example/skills"
COMMIT = "a" * 40
SKILL_PATH = "skills/research"
TREE_DIGEST = "b" * 64


class LocalSkillInstallApprovalStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [1_800_000_000.0]
        self.store = LocalSkillInstallApprovalStore(
            Path(self.temp.name) / "approvals.sqlite3",
            clock=lambda: self.now[0],
        )

    def issue(self, **kwargs):
        values = dict(
            owner_id=OWNER, repository=REPOSITORY, commit=COMMIT,
            skill_path=SKILL_PATH, tree_digest=TREE_DIGEST,
            confirmed=True, ttl_seconds=60,
        )
        values.update(kwargs)
        return self.store.issue(**values)

    def consume(self, token, **kwargs):
        values = dict(
            owner_id=OWNER, operation="install", repository=REPOSITORY,
            commit=COMMIT, skill_path=SKILL_PATH, tree_digest=TREE_DIGEST,
        )
        values.update(kwargs)
        return self.store.consume(token=token, **values)

    def test_issue_persists_only_hash_and_consumes_exact_binding_once(self):
        token = self.issue()
        self.assertTrue(self.consume(token))
        self.assertFalse(self.consume(token))
        with self.store._connect() as connection:
            row = connection.execute(
                "SELECT grant_hash, state FROM skill_install_approvals"
            ).fetchone()
        self.assertNotEqual(row[0], token)
        self.assertEqual(row[1], "consumed")
        self.assertEqual(
            [event["action"] for event in self.store.audit_events(owner_id=OWNER)],
            ["issued", "consumed"],
        )

    def test_rejects_confirmation_omission_and_invalid_ttl(self):
        with self.assertRaisesRegex(PermissionError, "approval_required"):
            self.issue(confirmed=False)
        with self.assertRaisesRegex(ValueError, "ttl_invalid"):
            self.issue(ttl_seconds=301)

    def test_owner_repository_commit_path_and_digest_are_all_bound(self):
        token = self.issue()
        self.assertFalse(self.consume(token, owner_id="local-other-owner-123456789012"))
        self.assertFalse(self.consume(token, repository="other/skills"))
        self.assertFalse(self.consume(token, commit="c" * 40))
        self.assertFalse(self.consume(token, skill_path="skills/other"))
        self.assertFalse(self.consume(token, tree_digest="d" * 64))
        self.assertTrue(self.consume(token))

    def test_expired_and_revoked_grants_cannot_be_consumed(self):
        expired = self.issue()
        self.now[0] += 61
        self.assertFalse(self.consume(expired))

        self.now[0] += 1
        revoked = self.issue()
        self.assertTrue(self.store.revoke(token=revoked, owner_id=OWNER))
        self.assertFalse(self.consume(revoked))
        self.assertEqual(
            [event["action"] for event in self.store.audit_events(owner_id=OWNER)],
            ["issued", "issued", "revoked"],
        )

    def test_wrong_operation_and_malformed_tokens_fail_closed(self):
        token = self.issue()
        self.assertFalse(self.consume(token, operation="execute"))
        self.assertFalse(self.consume("not-a-token"))

    def test_audit_is_owner_scoped_and_contains_no_raw_token(self):
        token = self.issue()
        events = self.store.audit_events(owner_id=OWNER)
        self.assertEqual(len(events), 1)
        self.assertNotIn(token, repr(events))
        self.assertEqual(self.store.audit_events(owner_id="local-other-owner-123456789012"), ())


if __name__ == "__main__":
    unittest.main()
