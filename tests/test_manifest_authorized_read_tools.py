import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.authorized_read_tools import AuthorizedReadOnlyTools, ToolPrincipal
from automation.manifest_authorized_read_tools import build_manifest_authorized_read_handler
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from automation.specialist_worker import SpecialistTaskWorker


class Provider:
    def __init__(self): self.prompts = []
    def is_available(self): return True
    def generate(self, prompt): self.prompts.append(prompt); return "Reviewed."


class ManifestAuthorizedReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        (self.workspace / "README.md").write_text("Workspace fixture", encoding="utf-8")
        self.now = datetime(2026, 12, 7, tzinfo=timezone.utc)
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite3"))
        self.activation = AgentActivationRegistry(
            str(root / "activation.sqlite3"), self.catalog,
            {"research": TrustedHandlerBinding(lambda value: value, frozenset({"research"}),
                                               frozenset({"workspace:read", "web:read"}))},
        )
        self.audit = []
        self.tools = AuthorizedReadOnlyTools(
            self.workspace, audit=self.audit.append,
            principal_is_trusted=lambda p: p.actor_id == "worker-service",
        )
        self.provider = Provider()
        self.tool_audit = SpecialistToolAuditStore(str(root / "tool-audit.sqlite3"))
        self.service = ToolPrincipal("worker-service", frozenset({"workspace:read", "workspace:write"}))
        self.handler = build_manifest_authorized_read_handler(
            self.provider, self.tools, self.activation, agent_id="research",
            principal_resolver=lambda: self.service, audit_store=self.tool_audit,
        )

    def approve(self, permissions=("workspace:read",)):
        manifest = {"agent_id":"research","name":"Research","version":"1.0.0",
                    "capabilities":["research"],"action":"emit","permissions":list(permissions)}
        submitted = self.catalog.submit(owner_id="owner", manifest=manifest, now=self.now)
        approved = self.catalog.review(reviewer_id="admin", agent_id="research", version="1.0.0",
                                        expected_digest=submitted["digest"], approve=True, now=self.now)
        self.activation.activate(actor_id="admin", agent_id="research", version="1.0.0",
                                 expected_digest=approved["digest"], now=self.now)
        return approved

    def request(self, calls=None):
        return json.dumps({"task":"Review workspace.", "tool_calls":calls or []})

    def test_manifest_grant_allows_read_and_preserves_service_audit_identity(self):
        self.approve()
        self.assertEqual(self.handler(self.request([{"name":"workspace.read","arguments":{"path":"README.md"}}])), "Reviewed.")
        self.assertIn("Workspace fixture", self.provider.prompts[0])
        self.assertEqual(self.audit[-1]["actor_id"], "worker-service")
        self.assertEqual(self.audit[-1]["outcome"], "succeeded")
        events = self.tool_audit.list_events(limit=20)
        self.assertEqual(events[-1]["event_type"], "invocation_completed")
        self.assertEqual(len({event["correlation_id"] for event in events}), 1)
        self.assertTrue(self.tool_audit.verify_integrity()["valid"])

    def test_worker_persists_trusted_gateway_correlation_on_task_timeline(self):
        self.approve()
        database = str(Path(self.tmp.name) / "tasks.sqlite3")
        store = WorkflowRunStore(database)
        permissions = {"task:create", "task:read", "task:progress", "task:complete",
                       "task:fail", "task:lease:renew"}
        runtime = TaskRuntime(store, authorize=lambda actor, action, _task:
                              actor == "worker-service" and action in permissions)
        runtime.enqueue(
            actor_id="worker-service", idempotency_key="gateway-task-1",
            name="agent-research-gateway-integration",
            steps=[{"name": "run", "action": "emit", "argument": self.request(),
                    "requires_approval": False}],
        )
        result = SpecialistTaskWorker(
            runtime, worker_id="integration-worker", service_actor_id="worker-service",
            handlers={"research": self.handler},
        ).run_once()
        self.assertEqual(result.state, "succeeded")
        task_events = runtime.events(actor_id="worker-service", task_id=result.task_id)
        checkpoint = [event for event in task_events
                      if "Specialist invocation:" in event.payload.get("message", "")]
        audit_events = self.tool_audit.list_events(limit=20)
        correlation_ids = {event["correlation_id"] for event in audit_events}
        self.assertEqual(len(checkpoint), 1)
        self.assertEqual(len(correlation_ids), 1)
        self.assertIn(next(iter(correlation_ids)), checkpoint[0].payload["message"])

    def test_manifest_missing_permission_denies_even_when_service_has_it(self):
        self.approve(("web:read",))
        with self.assertRaises(PermissionError):
            self.handler(self.request([{"name":"workspace.read","arguments":{"path":"README.md"}}]))
        self.assertEqual(self.provider.prompts, [])
        self.assertEqual(self.audit[-1]["outcome"], "denied")
        decisions = [e for e in self.tool_audit.list_events(limit=20) if e["event_type"] == "tool_authorization"]
        self.assertEqual(decisions[-1]["outcome"], "denied")
        self.assertEqual(decisions[-1]["payload"]["reason"], "manifest_grant_missing")
        failed = [e for e in self.tool_audit.list_events(limit=20) if e["event_type"] == "invocation_failed"]
        self.assertEqual(failed[-1]["payload"]["failure_class"], "authorization_denied")
        self.assertIsInstance(failed[-1]["payload"]["duration_ms"], int)

    def test_provider_failure_records_low_cardinality_class_and_duration(self):
        self.approve()
        def fail_provider(_prompt):
            raise RuntimeError("provider detail must not enter audit payload")
        self.provider.generate = fail_provider
        with self.assertRaises(RuntimeError):
            self.handler(self.request())
        failed = [event for event in self.tool_audit.list_events(limit=20)
                  if event["event_type"] == "invocation_failed"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["payload"]["failure_class"], "execution_failed")
        self.assertIsInstance(failed[0]["payload"]["duration_ms"], int)
        self.assertNotIn("provider detail", str(failed[0]["payload"]))

    def test_deactivation_is_rechecked_and_fails_closed(self):
        approved = self.approve()
        self.activation.deactivate(actor_id="admin", agent_id="research", expected_version="1.0.0",
                                   expected_digest=approved["digest"], now=self.now)
        with self.assertRaises(PermissionError): self.handler(self.request())
        self.assertEqual(self.provider.prompts, [])

    def test_missing_activation_fails_closed(self):
        with self.assertRaises(PermissionError): self.handler(self.request())
        self.assertEqual(self.provider.prompts, [])


if __name__ == "__main__": unittest.main()
