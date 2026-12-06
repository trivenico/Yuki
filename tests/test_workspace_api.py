import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.workspaces import AuthenticatedWorkspaceAPI
from core.auth import BuiltInAuthService
from core.workspace_membership import SQLiteWorkspaceMembershipStore


class AuthenticatedWorkspaceAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.auth = BuiltInAuthService(
            str(Path(self.temp.name) / "auth.sqlite"), password_iterations=100_000,
        )
        self.admin = self.auth.bootstrap_admin("workspace-admin", "a secure admin password")
        self.admin_session = self.auth.authenticate("workspace-admin", "a secure admin password")
        self.member = self.auth.create_account("workspace-member", "a secure member password")
        self.member_session = self.auth.authenticate("workspace-member", "a secure member password")
        self.allowed = True
        self.store = SQLiteWorkspaceMembershipStore(
            self.auth.database_path,
            authorize=lambda actor, action, workspace: self.allowed,
        )
        self.api = AuthenticatedWorkspaceAPI(
            _Downstream(), self.auth, self.store,
            authorize_action=lambda user, action, workspace: self.allowed,
        )

    def tearDown(self):
        self.temp.cleanup()

    def request(self, method, path, token, payload=None):
        async def run():
            sent = []
            body = json.dumps(payload).encode() if payload is not None else b""
            received = False
            async def receive():
                nonlocal received
                if received:
                    return {"type": "http.disconnect"}
                received = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            await self.api(
                {"type": "http", "method": method, "path": path,
                 "headers": [(b"authorization", f"Bearer {token}".encode())],
                 "query_string": b""},
                receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def test_create_workspace_and_list_memberships(self):
        status, body = self.request(
            "POST", "/v1/workspaces", self.admin_session.token,
            {"display_name": "Yuki Team"},
        )
        self.assertEqual(status, 201)
        workspace_id = body["workspace_id"]
        self.assertTrue(workspace_id.startswith("ws-"))
        status, body = self.request(
            "GET", "/v1/workspaces/me", self.admin_session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["workspace_ids"], [workspace_id])

    def test_add_and_revoke_member_updates_recovery_owner_resolution(self):
        workspace_id = self.store.create_workspace(self.admin.user_id, "Team")
        path = f"/v1/workspaces/{workspace_id}/members"
        status, body = self.request(
            "POST", path, self.admin_session.token,
            {"user_id": self.member.user_id, "role": "member"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(
            self.store.resolve_unique_workspace_for_user(self.member.user_id),
            workspace_id,
        )
        status, body = self.request(
            "DELETE", path + "/" + self.member.user_id, self.admin_session.token,
        )
        self.assertEqual(status, 200)
        self.assertIsNone(
            self.store.resolve_unique_workspace_for_user(self.member.user_id)
        )

    def test_audit_endpoint_records_grant_and_revocation(self):
        workspace_id = self.store.create_workspace(self.admin.user_id, "Audited")
        member_path = f"/v1/workspaces/{workspace_id}/members"
        self.request(
            "POST", member_path, self.admin_session.token,
            {"user_id": self.member.user_id},
        )
        self.request(
            "DELETE", member_path + "/" + self.member.user_id,
            self.admin_session.token,
        )
        status, body = self.request(
            "GET", f"/v1/workspaces/{workspace_id}/audit", self.admin_session.token,
        )
        self.assertEqual(status, 200)
        actions = [event["action"] for event in body["events"]]
        self.assertIn("workspace.created", actions)
        self.assertIn("membership.granted", actions)
        self.assertIn("membership.revoked", actions)

    def test_owner_transfer_endpoint_changes_authority(self):
        workspace_id = self.store.create_workspace(self.admin.user_id, "Team")
        self.store.add_member(self.admin.user_id, workspace_id, self.member.user_id, "admin")
        status, body = self.request(
            "POST", f"/v1/workspaces/{workspace_id}/owner", self.admin_session.token,
            {"user_id": self.member.user_id},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ownership_transferred": True})
        with self.assertRaises(Exception):
            self.store.transfer_ownership(self.admin.user_id, workspace_id, self.admin.user_id)

    def test_workspace_disable_endpoint_revokes_owner_resolution(self):
        workspace_id = self.store.create_workspace(self.admin.user_id, "Disabled")
        status, body = self.request(
            "DELETE", f"/v1/workspaces/{workspace_id}", self.admin_session.token,
        )
        self.assertEqual(status, 200)
        self.assertIsNone(
            self.store.resolve_unique_workspace_for_user(self.admin.user_id)
        )
        events = self.store.list_audit_events(self.admin.user_id, workspace_id)
        self.assertIn("workspace.disabled", {event["action"] for event in events})

    def test_missing_session_is_rejected(self):
        async def run():
            sent = []
            async def receive():
                return {"type": "http.request", "body": b"{}", "more_body": False}
            async def send(message):
                sent.append(message)
            await self.api(
                {"type": "http", "method": "POST", "path": "/v1/workspaces",
                 "headers": [], "query_string": b""}, receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        status, body = asyncio.run(run())
        self.assertEqual(status, 401)
        self.assertEqual(body, {"error": "authentication_required"})

    def test_action_policy_denial_fails_closed(self):
        self.allowed = False
        status, body = self.request(
            "POST", "/v1/workspaces", self.admin_session.token,
            {"display_name": "Denied"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(body, {"error": "workspace_action_denied"})

    def test_invalid_body_and_unknown_route_are_rejected(self):
        status, _ = self.request(
            "POST", "/v1/workspaces", self.admin_session.token,
            {"display_name": "Team", "owner_id": "forged"},
        )
        self.assertEqual(status, 400)
        status, _ = self.request(
            "GET", "/v1/workspaces/not-a-workspace/members", self.admin_session.token,
        )
        self.assertEqual(status, 404)


class _Downstream:
    async def __call__(self, scope, receive, send):
        await AuthenticatedWorkspaceAPI._respond(send, 404, {"error": "not_found"})


if __name__ == "__main__":
    unittest.main()
