import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.agents import AuthenticatedAgentRegistryAPI
from automation.agent_catalog import AgentManifestStore
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class _App:
    async def __call__(self, scope, receive, send):
        body = b'{"fallback":true}'
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})


class _Auth:
    def __init__(self):
        self.users = {
            "owner": SimpleNamespace(user_id="owner-1", permissions=frozenset({"agents:read"})),
            "other": SimpleNamespace(user_id="other-1", permissions=frozenset({"agents:read"})),
            "admin": SimpleNamespace(
                user_id="admin-1", permissions=frozenset({"agents:read", "agents:manage"}),
            ),
        }

    def resolve_session(self, token):
        return self.users.get(token)


class AuthenticatedAgentManifestAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        store = WorkflowRunStore(str(root / "tasks.sqlite"))
        runtime = TaskRuntime(store, authorize=lambda *_args: True)
        self.coordinator = SpecialistAgentCoordinator(
            runtime, str(root / "agents.sqlite"), (),
            authorize=lambda *_args: True,
        )
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite"))
        self.api = AuthenticatedAgentRegistryAPI(
            _App(), _Auth(), self.coordinator, agent_manifest_store=self.catalog,
        )
        self.manifest = {
            "agent_id": "research", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        }

    def request(self, method, path, token, body=None):
        payload = b"" if body is None else json.dumps(body).encode("utf-8")
        messages = [{"type": "http.request", "body": payload, "more_body": False}]
        sent = []

        async def receive():
            return messages.pop(0)

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http", "method": method, "path": path,
            "headers": [(b"authorization", ("Bearer " + token).encode("ascii"))],
        }
        asyncio.run(self.api(scope, receive, send))
        start = next(item for item in sent if item["type"] == "http.response.start")
        response = next(item for item in sent if item["type"] == "http.response.body")
        return start["status"], json.loads(response["body"] or b"{}")

    def test_owner_submission_uses_authenticated_identity_and_admin_review(self):
        status, response = self.request(
            "POST", "/v1/agent-manifests", "owner", {"manifest": self.manifest},
        )
        self.assertEqual(status, 201)
        digest = response["manifest"]["digest"]
        self.assertEqual(response["manifest"]["owner_id"], "owner-1")
        self.assertEqual(self.request("GET", "/v1/agent-manifests/pending", "other")[0], 403)
        self.assertEqual(self.request(
            "GET", "/v1/agent-manifests/research/1.0.0", "other",
        )[0], 404)
        self.assertEqual(self.request(
            "GET", "/v1/agent-manifests/research/1.0.0", "owner",
        )[0], 200)
        status, reviewed = self.request(
            "POST", "/v1/agent-manifests/research/1.0.0/review", "admin",
            {"digest": digest, "approve": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(reviewed["manifest"]["state"], "approved")
        status, discovered = self.request("GET", "/v1/agent-manifests", "other")
        self.assertEqual(status, 200)
        self.assertEqual(discovered["manifests"][0]["manifest"]["agent_id"], "research")

    def test_revoke_and_audit_are_admin_or_owner_scoped(self):
        submitted = self.catalog.submit(owner_id="owner-1", manifest=self.manifest)
        self.catalog.review(
            reviewer_id="admin-1", agent_id="research", version="1.0.0",
            expected_digest=submitted["digest"], approve=True,
        )
        status, _ = self.request(
            "POST", "/v1/agent-manifests/research/1.0.0/revoke", "admin",
            {"digest": submitted["digest"]},
        )
        self.assertEqual(status, 200)
        status, events = self.request(
            "GET", "/v1/agent-manifests/research/1.0.0/audit", "admin",
        )
        self.assertEqual(status, 200)
        self.assertEqual([item["action"] for item in events["events"]],
                         ["submitted", "approved", "revoked"])

    def test_client_cannot_supply_owner_identity_or_read_without_permission(self):
        status, response = self.request(
            "POST", "/v1/agent-manifests", "owner",
            {"manifest": self.manifest, "owner_id": "forged-owner"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.request("GET", "/v1/agent-manifests", "owner")[0], 200)


    def test_duplicate_authorization_headers_are_rejected(self):
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http", "method": "GET", "path": "/v1/agent-manifests",
            "headers": [
                (b"authorization", b"Bearer owner"),
                (b"authorization", b"Bearer admin"),
            ],
        }
        asyncio.run(self.api(scope, receive, send))
        response = next(item for item in sent if item["type"] == "http.response.start")
        self.assertEqual(response["status"], 401)

    def test_manifest_request_parser_rejects_duplicate_keys_and_non_finite_values(self):
        async def parse(raw):
            messages = [{"type": "http.request", "body": raw, "more_body": False}]

            async def receive():
                return messages.pop(0)

            return await AuthenticatedAgentRegistryAPI._body(receive)

        with self.assertRaisesRegex(ValueError, "duplicate_json_key"):
            asyncio.run(parse(b'{"manifest":{},"manifest":{}}'))
        with self.assertRaisesRegex(ValueError, "non_finite_json_value"):
            asyncio.run(parse(b'{"manifest":{"bad":NaN}}'))

    def test_governance_overview_is_admin_only(self):
        self.catalog.submit(owner_id="owner-1", manifest=self.manifest)
        status, response = self.request(
            "GET", "/v1/agent-manifests/governance", "admin",
        )
        self.assertEqual(status, 200)
        self.assertEqual(response["manifests"][0]["owner_id"], "owner-1")
        self.assertEqual(
            self.request("GET", "/v1/agent-manifests/governance", "owner")[0],
            403,
        )


if __name__ == "__main__":
    unittest.main()
