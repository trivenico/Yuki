import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.authorized_read_tools import (
    AuthorizedReadOnlyTools, SECURE_DESCRIPTOR_ACCESS, ToolPrincipal,
)
from automation.manifest_authorized_read_tools import build_manifest_authorized_read_handler
from automation.specialist_tool_audit import SpecialistToolAuditStore


class Provider:
    def __init__(self):
        self.prompts = []

    def is_available(self):
        return True

    def generate(self, prompt):
        self.prompts.append(prompt)
        return "Reviewed."


class ManifestAuthorizedReadAuditTests(unittest.TestCase):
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
            {"research": TrustedHandlerBinding(
                lambda value: value, frozenset({"research"}),
                frozenset({"workspace:read", "web:read"}),
            )},
        )
        self.audit = []
        self.tools = AuthorizedReadOnlyTools(
            self.workspace, audit=self.audit.append,
            principal_is_trusted=lambda principal: principal.actor_id == "worker-service",
        )
        self.provider = Provider()
        self.ledger = SpecialistToolAuditStore(str(root / "tool-audit.sqlite3"))
        self.service = ToolPrincipal(
            "worker-service", frozenset({"workspace:read", "workspace:write"}),
        )
        self.handler = build_manifest_authorized_read_handler(
            self.provider, self.tools, self.activation, agent_id="research",
            principal_resolver=lambda: self.service, audit_store=self.ledger,
        )

    def approve(self, permissions=("workspace:read",)):
        manifest = {
            "agent_id": "research", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit",
            "permissions": list(permissions),
        }
        submitted = self.catalog.submit(owner_id="owner", manifest=manifest, now=self.now)
        approved = self.catalog.review(
            reviewer_id="admin", agent_id="research", version="1.0.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        self.activation.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=approved["digest"], expected_active_version=None, now=self.now,
        )
        return approved

    @staticmethod
    def request(calls=None):
        return json.dumps({"task": "Review workspace.", "tool_calls": calls or []})

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_correlated_hash_chain_records_success_without_raw_content(self):
        self.approve()
        self.assertEqual(self.handler(self.request([{
            "name": "workspace.read", "arguments": {"path": "README.md"},
        }])), "Reviewed.")
        events = self.ledger.list_events(limit=20)
        self.assertEqual(events[0]["event_type"], "invocation_started")
        self.assertEqual(events[-1]["event_type"], "invocation_completed")
        self.assertEqual(len({event["correlation_id"] for event in events}), 1)
        self.assertTrue(self.ledger.verify_integrity()["valid"])
        payloads = json.dumps([event["payload"] for event in events])
        self.assertNotIn("Workspace fixture", payloads)
        self.assertNotIn("README.md", payloads)

    @unittest.skipUnless(SECURE_DESCRIPTOR_ACCESS, "secure descriptor-relative access is unavailable")
    def test_missing_manifest_permission_is_audited_and_denied(self):
        self.approve(("web:read",))
        with self.assertRaises(PermissionError):
            self.handler(self.request([{
                "name": "workspace.read", "arguments": {"path": "README.md"},
            }]))
        events = self.ledger.list_events(limit=20)
        denied = [event for event in events if event["event_type"] == "tool_authorization"]
        self.assertEqual(denied[-1]["outcome"], "denied")
        self.assertEqual(denied[-1]["payload"]["reason"], "manifest_grant_missing")
        self.assertEqual(events[-1]["event_type"], "invocation_failed")
        self.assertEqual(self.provider.prompts, [])

    def test_audit_capacity_exhaustion_blocks_tool_execution(self):
        self.approve()
        tiny = SpecialistToolAuditStore(
            str(Path(self.tmp.name) / "tiny.sqlite3"), max_entries=1,
        )
        handler = build_manifest_authorized_read_handler(
            self.provider, self.tools, self.activation, agent_id="research",
            principal_resolver=lambda: self.service, audit_store=tiny,
        )
        with self.assertRaises(RuntimeError):
            handler(self.request([{
                "name": "workspace.read", "arguments": {"path": "README.md"},
            }]))
        self.assertEqual(self.provider.prompts, [])
        self.assertEqual(self.audit, [])


if __name__ == "__main__":
    unittest.main()
