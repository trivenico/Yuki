import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.approval_audit import SQLiteApprovalAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger

from skills.mcp_plugin import MCPPluginSkill
from skills.registry import SkillRegistry

SERVER = {"name": "docs", "endpoint": "https://mcp.example.com/mcp",
          "allowed_hosts": ["mcp.example.com"], "allowed_tools": ["search_docs"]}


class MCPPluginSkillTests(unittest.TestCase):
    def test_rejects_duplicate_or_invalid_server_config(self):
        with self.assertRaises(ValueError):
            MCPPluginSkill([SERVER, SERVER])
        with self.assertRaises(ValueError):
            MCPPluginSkill([{"name": "docs", "endpoint": "https://mcp.example.com",
                             "allowed_hosts": [], "allowed_tools": []}])

    def test_rejects_raw_credentials_or_unknown_server_configuration_fields(self):
        with self.assertRaisesRegex(ValueError, "credentials must be injected"):
            MCPPluginSkill([{**SERVER, "access_token": "must-not-be-configured"}])
        with self.assertRaises(ValueError):
            MCPPluginSkill([SERVER], token_providers={"unknown": lambda: "token"})

    def test_requires_explicit_configured_server(self):
        result = MCPPluginSkill([]).run(json.dumps({"action": "list", "server": "docs"}))
        self.assertFalse(result.ok)

    def test_rejects_credentials_and_unknown_fields_in_skill_arguments(self):
        skill = MCPPluginSkill([SERVER])
        result = skill.run(json.dumps({"action": "list", "server": "docs", "access_token": "secret"}))
        self.assertFalse(result.ok)
        self.assertIn("credentials are never accepted", result.message)

    def test_rejects_oversized_or_non_text_skill_arguments(self):
        skill = MCPPluginSkill([SERVER])
        self.assertFalse(skill.run(" " * 64001).ok)
        self.assertFalse(skill.run(None).ok)

    @patch("skills.mcp_plugin.MCPHTTPClient")
    def test_list_only_returns_allowlisted_tools(self, factory):
        client = factory.return_value
        client.list_tools.return_value = [{"name": "search_docs", "description": "search", "input_schema": {}},
                                          {"name": "delete_all", "description": "unsafe", "input_schema": {}}]
        result = MCPPluginSkill([SERVER]).run(json.dumps({"action": "list", "server": "docs"}))
        self.assertTrue(result.ok)
        self.assertEqual([t["name"] for t in result.data["tools"]], ["search_docs"])
        client.initialize.assert_called_once()
        client.call_tool.assert_not_called()

    @patch("skills.mcp_plugin.MCPHTTPClient")
    def test_call_requires_exact_confirmation_and_allowlisted_tool(self, factory):
        client = factory.return_value
        client.call_tool.return_value = {"result": {"ok": True}, "untrusted": True}
        with tempfile.TemporaryDirectory() as tmp:
            ledger = SQLiteToolExecutionLedger(str(Path(tmp) / "ledger.sqlite3"))
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            skill = MCPPluginSkill([SERVER], execution_ledger=ledger, execution_audit_log=audit)
            bad = skill.run(json.dumps({"action": "call", "server": "docs", "tool": "search_docs", "arguments": {}}))
            self.assertFalse(bad.ok)
            client.call_tool.assert_not_called()
            good = skill.run(json.dumps({"action": "call", "server": "docs", "tool": "search_docs",
                                         "arguments": {"q": "hello"}, "confirm": "CALL docs/search_docs"}))
            self.assertTrue(good.ok)
            kwargs = client.call_tool.call_args.kwargs
            self.assertEqual(set(kwargs), {"execution_id", "call_id"})
            self.assertRegex(kwargs["execution_id"], r"^[a-f0-9]{64}$")
            self.assertRegex(kwargs["call_id"], r"^mcp_[a-f0-9]{32}$")

    @patch("skills.mcp_plugin.MCPHTTPClient")
    def test_trusted_token_provider_is_injected_without_entering_skill_arguments(self, factory):
        provider = MagicMock(return_value="short-lived-token")
        skill = MCPPluginSkill([SERVER], token_providers={"docs": provider})
        result = skill.run(json.dumps({"action": "list", "server": "docs"}))
        self.assertTrue(result.ok)
        self.assertEqual(factory.call_args.kwargs["access_token_provider"], provider)
        provider.assert_not_called()

    def test_call_fails_closed_without_host_durable_execution_dependencies(self):
        with patch("skills.mcp_plugin.MCPHTTPClient") as factory:
            skill = MCPPluginSkill([SERVER])
            result = skill.run(json.dumps({"action": "call", "server": "docs",
                "tool": "search_docs", "arguments": {"q": "x"},
                "confirm": "CALL docs/search_docs"}))
            self.assertFalse(result.ok)
            self.assertIn("durable audit and execution ledger", result.message)
            factory.assert_not_called()

    def test_registry_composes_private_mcp_stores_and_recovery_scanner(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = SkillRegistry.defaults(tmp, mcp_servers=[SERVER])
            self.assertIsInstance(registry.mcp_execution_ledger, SQLiteToolExecutionLedger)
            self.assertIsInstance(registry.mcp_execution_audit_log, SQLiteApprovalAuditLog)
            self.assertIsNotNone(registry.mcp_recovery_scanner)
            skill = registry.get("mcp_plugin")
            self.assertIs(skill._execution_ledger, registry.mcp_execution_ledger)
            self.assertIs(skill._execution_audit_log, registry.mcp_execution_audit_log)
            self.assertTrue((Path(tmp) / ".yuki_state").is_dir())

    def test_registry_uses_explicit_shared_mcp_state_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            shared_state = Path(tmp) / "shared-state"
            registry = SkillRegistry.defaults(
                workspace, mcp_servers=[SERVER], mcp_state_dir=shared_state,
            )
            self.assertEqual(
                Path(registry.mcp_execution_ledger.database_path),
                shared_state / "mcp_tool_execution.sqlite3",
            )
            self.assertEqual(
                Path(registry.mcp_execution_audit_log.database_path),
                shared_state / "mcp_execution_audit.sqlite3",
            )
            self.assertTrue(shared_state.is_dir())
            self.assertFalse((workspace / ".yuki_state").exists())

    def test_unknown_action_fails_closed(self):
        result = MCPPluginSkill([SERVER]).run(json.dumps({"action": "exec", "server": "docs"}))
        self.assertFalse(result.ok)


if __name__ == "__main__":
    unittest.main()
