"""Tests for fresh-session workspace authorization."""
from dataclasses import dataclass
import tempfile
import unittest
from pathlib import Path

from core.auth import BuiltInAuthService

from core.workspace_session_authorizer import (
    FreshWorkspaceAuthorizer,
    WorkspaceAuthorizationError,
)


@dataclass(frozen=True)
class User:
    user_id: str


class FreshWorkspaceAuthorizerTests(unittest.TestCase):
    def setUp(self):
        self.active = True
        self.member = True
        self.session_calls = 0
        self.membership_calls = 0
        self.events = []

        def resolve(token):
            self.session_calls += 1
            return User("user-1") if token == "transport-secret" and self.active else None

        def membership(actor, workspace, resource, action, revision):
            self.membership_calls += 1
            return (
                actor == "user-1" and workspace == "workspace-1"
                and resource == "source-1" and action == "knowledge:read"
                and revision == "policy-7" and self.member
            )

        self.authorizer = FreshWorkspaceAuthorizer(
            resolve_session=resolve,
            membership_check=membership,
            audit=self.events.append,
        )

    def authorize(self):
        return self.authorizer.authorize(
            session_token="transport-secret",
            workspace_id="workspace-1",
            resource_id="source-1",
            action="knowledge:read",
            policy_revision="policy-7",
            task_id="task-1",
        )

    def test_resolves_live_session_and_current_membership_each_call(self):
        self.authorize()
        self.active = False
        with self.assertRaises(WorkspaceAuthorizationError):
            self.authorize()
        self.assertEqual(self.session_calls, 2)
        self.assertEqual(self.membership_calls, 1)
        self.assertEqual(self.events[-1]["outcome"], "denied")

    def test_membership_revocation_is_observed_on_next_boundary(self):
        self.authorize()
        self.member = False
        with self.assertRaises(WorkspaceAuthorizationError):
            self.authorize()
        self.assertEqual(self.session_calls, 2)
        self.assertEqual(self.membership_calls, 2)

    def test_context_binds_resource_action_revision_and_session_fingerprint(self):
        context = self.authorize()
        self.assertEqual(context.actor_id, "user-1")
        self.assertEqual(context.workspace_id, "workspace-1")
        self.assertEqual(context.resource_id, "source-1")
        self.assertEqual(context.action, "knowledge:read")
        self.assertEqual(context.policy_revision, "policy-7")
        self.assertEqual(len(context.session_fingerprint), 64)
        self.assertNotIn("transport-secret", repr(context))
        self.assertNotIn("transport-secret", repr(self.events))

    def test_non_true_membership_decision_denies(self):
        self.authorizer = FreshWorkspaceAuthorizer(
            resolve_session=lambda _: User("user-1"),
            membership_check=lambda *_: 1,
            audit=self.events.append,
        )
        with self.assertRaises(WorkspaceAuthorizationError):
            self.authorize()

    def test_integrates_with_live_builtin_auth_session_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            service = BuiltInAuthService(
                str(Path(directory) / "auth.sqlite3"),
                password_iterations=100_000,
            )
            service.create_account("knowledge-user", "correct horse battery staple")
            issued = service.authenticate("knowledge-user", "correct horse battery staple")
            authorizer = FreshWorkspaceAuthorizer(
                resolve_session=service.resolve_session,
                membership_check=lambda actor, workspace, resource, action, revision: (
                    actor == issued.user.user_id and workspace == "workspace-1"
                    and resource == "source-1" and action == "knowledge:read"
                    and revision == "policy-7"
                ),
                audit=self.events.append,
            )
            args = dict(
                session_token=issued.token,
                workspace_id="workspace-1",
                resource_id="source-1",
                action="knowledge:read",
                policy_revision="policy-7",
            )
            self.assertEqual(authorizer.authorize(**args).actor_id, issued.user.user_id)
            self.assertTrue(service.revoke_session(issued.token))
            with self.assertRaises(WorkspaceAuthorizationError):
                authorizer.authorize(**args)
            self.assertEqual(self.events[-1]["outcome"], "denied")
            self.assertNotIn(issued.token, repr(self.events))

    def test_audit_failure_prevents_authorization(self):
        self.authorizer = FreshWorkspaceAuthorizer(
            resolve_session=lambda _: User("user-1"),
            membership_check=lambda *_: True,
            audit=lambda _: (_ for _ in ()).throw(OSError("audit unavailable")),
        )
        with self.assertRaises(WorkspaceAuthorizationError):
            self.authorize()


if __name__ == "__main__":
    unittest.main()
