import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.agents import AuthenticatedAgentRegistryAPI
from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class _App:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


class _Auth:
    def resolve_session(self, token):
        users = {
            "reader": SimpleNamespace(user_id="reader-1", permissions=frozenset({"agents:read"})),
            "admin": SimpleNamespace(user_id="admin-1", permissions=frozenset({"agents:read", "agents:manage"})),
        }
        return users.get(token)


class AuthenticatedAgentActivationAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        task_runtime = TaskRuntime(
            WorkflowRunStore(str(root / "tasks.sqlite")),
            authorize=lambda *_args: True,
        )
        coordinator = SpecialistAgentCoordinator(
            task_runtime, str(root / "agents.sqlite"), (),
            authorize=lambda *_args: True,
        )
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite"))
        self.activation = AgentActivationRegistry(
            str(root / "activation.sqlite"), self.catalog,
            {"research": TrustedHandlerBinding(
                lambda value: "trusted:" + value,
                frozenset({"research"}), frozenset(),
            )},
        )
        self.api = AuthenticatedAgentRegistryAPI(
            _App(), _Auth(), coordinator,
            agent_manifest_store=self.catalog,
            agent_activation_registry=self.activation,
        )
        submitted = self.catalog.submit(owner_id="owner-1", manifest={
            "agent_id": "research", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        })
        self.approved = self.catalog.review(
            reviewer_id="admin-1", agent_id="research", version="1.0.0",
            expected_digest=submitted["digest"], approve=True,
        )

    def request(self, method, path, token, body=None, extra_headers=()):
        payload = b"" if body is None else json.dumps(body).encode("utf-8")
        messages = [{"type": "http.request", "body": payload, "more_body": False}]
        sent = []
        async def receive():
            return messages.pop(0)
        async def send(message):
            sent.append(message)
        scope = {
            "type": "http", "method": method, "path": path,
            "headers": [(b"authorization", ("Bearer " + token).encode("ascii")), *extra_headers],
        }
        asyncio.run(self.api(scope, receive, send))
        start = next(item for item in sent if item["type"] == "http.response.start")
        response = next(item for item in sent if item["type"] == "http.response.body")
        return start["status"], json.loads(response["body"] or b"{}")

    def test_duplicate_authorization_headers_are_rejected(self):
        status, _ = self.request(
            "GET", "/v1/agent-activations", "reader",
            extra_headers=((b"Authorization", b"Bearer admin"),),
        )
        self.assertEqual(status, 401)

    def test_activation_requires_admin_and_exact_approved_digest(self):
        path = "/v1/agent-activations/research"
        self.assertEqual(self.request("POST", path, "reader", {
            "version": "1.0.0", "digest": self.approved["digest"], "expected_active_version": None,
        })[0], 403)
        self.assertEqual(self.request("POST", path, "admin", {
            "version": "1.0.0", "digest": "0" * 64, "expected_active_version": None,
        })[0], 409)
        status, result = self.request("POST", path, "admin", {
            "version": "1.0.0", "digest": self.approved["digest"], "expected_active_version": None,
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["activation"]["state"], "active")
        self.assertEqual(self.activation.resolve(agent_id="research").handler("query"), "trusted:query")

    def test_reader_can_list_active_pins_but_cannot_mutate_collection(self):
        self.assertEqual(self.request("GET", "/v1/agent-activations", "reader")[0], 200)
        self.assertEqual(self.request("GET", "/v1/agent-activations", "admin")[1], {"activations": []})
        self.activation.activate(
            actor_id="admin-1", agent_id="research", version="1.0.0",
            expected_digest=self.approved["digest"], expected_active_version=None,
        )
        status, result = self.request("GET", "/v1/agent-activations", "reader")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["activations"]), 1)
        self.assertEqual(result["activations"][0]["agent_id"], "research")
        self.assertEqual(
            self.request("POST", "/v1/agent-activations", "admin", {"unexpected": True})[0],
            405,
        )
        self.assertEqual(self.request("GET", "/v1/agent-activations", "unknown")[0], 401)

    def test_reader_can_inspect_activation_and_audit_but_not_change_it(self):
        self.activation.activate(
            actor_id="admin-1", agent_id="research", version="1.0.0",
            expected_digest=self.approved["digest"], expected_active_version=None,
        )
        path = "/v1/agent-activations/research"
        self.assertIsNotNone(self.activation.get_active(agent_id="research"))
        self.assertEqual(len(self.activation.audit(agent_id="research")), 1)
        status, active = self.request("GET", path, "reader")
        self.assertEqual(status, 200, active)
        status, audit = self.request("GET", path + "/audit", "reader")
        self.assertEqual(status, 200, audit)
        self.assertEqual(self.request("DELETE", path, "reader", {
            "version": "1.0.0", "digest": self.approved["digest"], "expected_active_version": None,
        })[0], 403)
        self.assertEqual(self.request("DELETE", path, "admin", {
            "version": "1.0.0", "digest": self.approved["digest"], "expected_active_version": None,
        })[0], 200)
        self.assertIsNone(self.activation.get_active(agent_id="research"))


if __name__ == "__main__":
    unittest.main()
