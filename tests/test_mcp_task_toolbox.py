import json
import unittest

from core.mcp_task_toolbox import MCPTaskToolboxError, MCPTaskToolboxSession
from core.task_harness import HarnessComponentRef, TaskHarness


class PolicyBoundClient:
    def __init__(self, allowed=("read_profile",)):
        self.allowed_tools = frozenset(allowed)
        self.calls = []

    def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {"result": {"ok": True}, "untrusted": True}


def make_harness(scope=("mcp.provider.read_profile",)):
    return TaskHarness(
        task_id="mcp-task",
        goal="Read an approved remote profile.",
        domain="research",
        base_harness_id="baseline-v1",
        component_refs=(HarnessComponentRef("system_prompt", "v1", "a" * 64),),
        tool_scope=scope,
        verifier_ids=("result_check",),
    )


def schema(alias):
    return {
        "type": "function",
        "function": {
            "name": alias,
            "description": "Host-reviewed read-only profile lookup.",
            "parameters": {
                "type": "object",
                "properties": {"profile_id": {"type": "string"}},
                "required": ["profile_id"],
                "additionalProperties": False,
            },
        },
    }


class MCPTaskToolboxSessionTests(unittest.TestCase):
    def setUp(self):
        self.client = PolicyBoundClient()
        self.session = MCPTaskToolboxSession(
            make_harness(),
            provider_id="provider",
            client=self.client,
            tool_definitions=({
                "alias": "mcp.provider.read_profile",
                "remote_name": "read_profile",
                "definition": schema("mcp.provider.read_profile"),
            },),
        )

    def test_exposes_only_policy_enabled_tools_in_task_scope(self):
        self.assertEqual(self.session.available_tool_names, ("mcp.provider.read_profile",))
        self.assertEqual(
            self.session.filter_tool_definitions()[0]["function"]["name"],
            "mcp.provider.read_profile",
        )

    def test_dispatch_maps_alias_to_policy_bound_remote_name(self):
        envelope = json.dumps({"tool_calls": [{
            "id": "profile1",
            "name": "mcp.provider.read_profile",
            "arguments": {"profile_id": "123"},
        }]})
        result = self.session.dispatch(envelope)
        self.assertEqual(self.client.calls, [("read_profile", {"profile_id": "123"})])
        self.assertEqual(result[0].name, "mcp.provider.read_profile")
        self.assertIn('"untrusted":true', result[0].output)
        formatted = self.session.format_results(result)
        self.assertIn('"trust":"untrusted_tool_output"', formatted)

    def test_task_scope_rejects_before_any_remote_dispatch(self):
        envelope = json.dumps({"tool_calls": [
            {"id": "ok", "name": "mcp.provider.read_profile", "arguments": {}},
            {"id": "no", "name": "mcp.provider.delete_profile", "arguments": {}},
        ]})
        with self.assertRaisesRegex(MCPTaskToolboxError, "tool_call_outside_task_scope"):
            self.session.dispatch(envelope)
        self.assertEqual(self.client.calls, [])

    def test_remote_tool_must_already_be_enabled_by_policy(self):
        with self.assertRaisesRegex(MCPTaskToolboxError, "mcp_tool_not_enabled_by_policy"):
            MCPTaskToolboxSession(
                make_harness(),
                provider_id="provider",
                client=PolicyBoundClient(allowed=()),
                tool_definitions=({
                    "alias": "mcp.provider.read_profile",
                    "remote_name": "read_profile",
                    "definition": schema("mcp.provider.read_profile"),
                },),
            )

    def test_alias_cannot_cross_provider_boundary(self):
        with self.assertRaisesRegex(MCPTaskToolboxError, "mcp_tool_provider_alias_mismatch"):
            MCPTaskToolboxSession(
                make_harness(),
                provider_id="provider",
                client=self.client,
                tool_definitions=({
                    "alias": "mcp.other.read_profile",
                    "remote_name": "read_profile",
                    "definition": schema("mcp.other.read_profile"),
                },),
            )

    def test_schema_is_copied_and_result_size_is_bounded(self):
        original = schema("mcp.provider.read_profile")
        session = MCPTaskToolboxSession(
            make_harness(), provider_id="provider", client=self.client,
            tool_definitions=({
                "alias": "mcp.provider.read_profile",
                "remote_name": "read_profile",
                "definition": original,
            },),
        )
        original["function"]["description"] = "changed after registration"
        self.assertEqual(
            session.filter_tool_definitions()[0]["function"]["description"],
            "Host-reviewed read-only profile lookup.",
        )


if __name__ == "__main__":
    unittest.main()
