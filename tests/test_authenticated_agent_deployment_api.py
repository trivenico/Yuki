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
from automation.agent_deployment import AgentDeploymentSupervisor
from automation.agent_health import AgentHealthStore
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


class AuthenticatedAgentDeploymentAPITests(unittest.TestCase):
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
                lambda value: value, frozenset({"research"}), frozenset(),
            )},
        )
        self.health = AgentHealthStore(str(root / "health.sqlite"))
        self.supervisor = AgentDeploymentSupervisor(
            str(root / "deployment.sqlite"), self.activation, self.health,
        )
        self.api = AuthenticatedAgentRegistryAPI(
            _App(), _Auth(), coordinator,
            agent_manifest_store=self.catalog,
            agent_activation_registry=self.activation,
            agent_deployment_supervisor=self.supervisor,
        )
        submitted = self.catalog.submit(owner_id="owner-1", manifest={
            "agent_id": "research", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        })
        self.approved = self.catalog.review(
            reviewer_id="admin-1", agent_id="research", version="1.0.0",
            expected_digest=submitted["digest"], approve=True,
        )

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

    def test_operator_sets_desired_state_and_reader_observes_drift(self):
        path = "/v1/agent-deployments/research"
        payload = {
            "desired_state": "active", "expected_generation": 0,
            "version": "1.0.0", "digest": self.approved["digest"],
        }
        self.assertEqual(self.request("PUT", path, "reader", payload)[0], 403)
        status, result = self.request("PUT", path, "admin", payload)
        self.assertEqual(status, 200)
        self.assertEqual(result["desired"]["generation"], 1)
        status, observed = self.request("GET", path, "reader")
        self.assertEqual(status, 200)
        self.assertEqual(observed["deployment"]["status"], "activation_drift")
        self.assertEqual(self.request("GET", "/v1/agent-deployments", "reader")[0], 200)
        status, events = self.request("GET", path + "/audit", "reader")
        self.assertEqual(status, 200)
        self.assertEqual(events["events"][0]["action"], "desired_active")

    def test_generation_conflict_and_stopped_transition_are_guarded(self):
        path = "/v1/agent-deployments/research"
        body = {
            "desired_state": "active", "expected_generation": 0,
            "version": "1.0.0", "digest": self.approved["digest"],
        }
        self.assertEqual(self.request("PUT", path, "admin", body)[0], 200)
        self.assertEqual(self.request("PUT", path, "admin", body)[0], 409)
        status, result = self.request("PUT", path, "admin", {
            "desired_state": "stopped", "expected_generation": 1,
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["desired"]["desired_state"], "stopped")

    def test_pending_manifest_cannot_become_desired_active(self):
        pending = self.catalog.submit(owner_id="owner-1", manifest={
            "agent_id": "pending", "name": "Pending", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        })
        status, _ = self.request("PUT", "/v1/agent-deployments/pending", "admin", {
            "desired_state": "active", "expected_generation": 0,
            "version": "1.0.0", "digest": pending["digest"],
        })
        self.assertEqual(status, 409)


if __name__ == "__main__":
    unittest.main()
