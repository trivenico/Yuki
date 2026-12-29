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
        self.audit_store = SpecialistToolAuditStore(str(root / "specialist-tool-audit.sqlite3"))
        self.service = ToolPrincipal(
            "worker-service", frozenset({"workspace:read", "workspace:write"}),
        )
        self.handler = build_manifest_authorized_read_handler(
            self.provider, self.tools, self.activation, agent_id="research",
            principal_resolver=lambda: self.service, audit_store=self.audit_store,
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

    def request(self, calls=None):
        return json.dumps({"task": "Review workspace.", "tool_calls": calls or []})

    @unittest.skipUnless(
        SECURE_DESCRIPTOR_ACCESS,
        "secure descriptor-relative workspace access is unavailable",
    )
    def test_manifest_grant_allows_read_and_preserves_service_audit_identity(self):
        self.approve()
        result = self.handler(self.request([{
            "name": "workspace.read", "arguments": {"path": "README.md"},
        }]))
        self.assertEqual(result, "Reviewed.")
        self.assertIn("Workspace fixture", self.provider.prompts[0])
        self.assertEqual(self.audit[-1]["actor_id"], "worker-service")
        self.assertEqual(self.audit[-1]["outcome"], "succeeded")

    @unittest.skipUnless(
        SECURE_DESCRIPTOR_ACCESS,
        "manifest permission denial requires a registered secure workspace tool",
    )
    def test_manifest_missing_permission_denies_even_when_service_has_it(self):
        self.approve(("web:read",))
        with self.assertRaises(PermissionError):
            self.handler(self.request([{
                "name": "workspace.read", "arguments": {"path": "README.md"},
            }]))
        self.assertEqual(self.provider.prompts, [])
        events = self.audit_store.list_events(limit=20)
        self.assertTrue(any(
            event["event_type"] == "tool_authorization"
            and event["outcome"] == "denied"
            and event["payload"].get("reason") == "manifest_grant_missing"
            for event in events
        ))

    def test_deactivation_is_rechecked_and_fails_closed(self):
        approved = self.approve()
        self.activation.deactivate(
            actor_id="admin", agent_id="research", expected_version="1.0.0",
            expected_digest=approved["digest"], now=self.now,
        )
        with self.assertRaises(PermissionError):
            self.handler(self.request())
        self.assertEqual(self.provider.prompts, [])

    def test_missing_activation_fails_closed(self):
        with self.assertRaises(PermissionError):
            self.handler(self.request())
        self.assertEqual(self.provider.prompts, [])

    def test_duplicate_json_keys_and_non_finite_constants_are_rejected(self):
        self.approve()
        for request in (
            '{"task":"one","task":"two","tool_calls":[]}',
            '{"task":"one","tool_calls":[],"extra":NaN}',
        ):
            with self.subTest(request=request):
                with self.assertRaises(ValueError):
                    self.handler(request)
        self.assertEqual(self.provider.prompts, [])

    def test_unapproved_or_unlisted_tool_never_reaches_provider(self):
        self.approve()
        with self.assertRaises(PermissionError):
            self.handler(self.request([{
                "name": "shell.exec", "arguments": {"command": "id"},
            }]))
        self.assertEqual(self.provider.prompts, [])

    @unittest.skipUnless(
        SECURE_DESCRIPTOR_ACCESS,
        "secure descriptor-relative workspace access is unavailable",
    )
    def test_successful_call_has_durable_correlated_audit(self):
        self.approve()
        self.handler(self.request([{
            "name": "workspace.read", "arguments": {"path": "README.md"},
        }]))
        events = self.audit_store.list_events(limit=20)
        self.assertEqual(events[0]["event_type"], "invocation_started")
        self.assertEqual(events[-1]["event_type"], "invocation_completed")
        self.assertEqual(len({event["correlation_id"] for event in events}), 1)
        self.assertTrue(self.audit_store.verify_integrity()["valid"])

    def test_tool_calls_and_request_size_are_bounded(self):
        self.approve()
        too_many = [{"name": "workspace.list", "arguments": {}}] * 6
        with self.assertRaises(ValueError):
            self.handler(self.request(too_many))
        with self.assertRaises(ValueError):
            self.handler("x" * 8_001)
        self.assertEqual(self.provider.prompts, [])


    @unittest.skipUnless(
        SECURE_DESCRIPTOR_ACCESS,
        "secure descriptor-relative workspace access is unavailable",
    )
    def test_effective_principal_is_limited_to_manifest_grants(self):
        self.approve(("workspace:read",))
        original_execute = self.tools.execute
        observed = []

        def capture_principal(**kwargs):
            observed.append(kwargs["principal"].permissions)
            return original_execute(**kwargs)

        self.tools.execute = capture_principal
        self.handler(self.request([{
            "name": "workspace.read", "arguments": {"path": "README.md"},
        }]))
        self.assertEqual(observed, [frozenset({"workspace:read"})])

    @unittest.skipUnless(
        SECURE_DESCRIPTOR_ACCESS,
        "secure descriptor-relative workspace access is unavailable",
    )
    def test_deactivation_between_reads_blocks_the_next_tool_call(self):
        approved = self.approve()
        original_execute = self.tools.execute
        executed = []

        def execute_then_revoke(**kwargs):
            result = original_execute(**kwargs)
            executed.append(kwargs["tool_name"])
            if len(executed) == 1:
                self.activation.deactivate(
                    actor_id="admin", agent_id="research",
                    expected_version="1.0.0", expected_digest=approved["digest"],
                    now=self.now,
                )
            return result

        self.tools.execute = execute_then_revoke
        with self.assertRaises(PermissionError):
            self.handler(self.request([
                {"name": "workspace.read", "arguments": {"path": "README.md"}},
                {"name": "workspace.list", "arguments": {}},
            ]))

        self.assertEqual(executed, ["workspace.read"])
        self.assertEqual(self.provider.prompts, [])


if __name__ == "__main__":
    unittest.main()
