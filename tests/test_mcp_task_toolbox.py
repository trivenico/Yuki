import json
import unittest

from core.mcp_client import MCPHTTPClient
from core.agent_execution_loop import AgentExecutionLoop
from core.mcp_task_toolbox import MCPTaskToolboxError, MCPTaskToolboxSession
from core.task_harness import HarnessComponentRef, TaskHarness
from core.task_toolbox import TaskToolboxSession, ToolboxEntry, ToolboxRegistry


def policy_bound_client(allowed=("read_profile",), *, approve=True):
    audit = []
    client = MCPHTTPClient(
        "https://mcp.example/rpc",
        allowed_hosts={"mcp.example"},
        allowed_tools=allowed,
        approver=lambda _name, _arguments: approve,
        access_token_provider=lambda: "test-token",
        execution_audit=lambda event, invocation, name: audit.append((event, invocation, name)),
    )
    calls = []
    def rpc(method, params=None, **_kwargs):
        calls.append((method, params))
        return {"content": [{"type": "text", "text": "profile"}]}
    client._rpc = rpc
    client.test_calls = calls
    client.test_audit = audit
    return client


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


class LocalPolicy:
    def authorize_tool(self, name):
        return name == "echo"


def make_composite_harness():
    return TaskHarness(
        task_id="composite-task",
        goal="Use local and remote tools in order.",
        domain="research",
        base_harness_id="baseline-v1",
        component_refs=(HarnessComponentRef("system_prompt", "v1", "a" * 64),),
        tool_scope=("echo", "mcp.provider.read_profile"),
        verifier_ids=("result_check",),
    )


class MCPTaskToolboxSessionTests(unittest.TestCase):
    def setUp(self):
        self.client = policy_bound_client()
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
        self.assertEqual(self.client.test_calls, [("read_profile", {"profile_id": "123"})])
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
        self.assertEqual(self.client.test_calls, [])

    def test_remote_tool_must_already_be_enabled_by_policy(self):
        with self.assertRaisesRegex(MCPTaskToolboxError, "mcp_tool_not_enabled_by_policy"):
            MCPTaskToolboxSession(
                make_harness(),
                provider_id="provider",
                client=policy_bound_client(allowed=()),
                tool_definitions=({
                    "alias": "mcp.provider.read_profile",
                    "remote_name": "read_profile",
                    "definition": schema("mcp.provider.read_profile"),
                },),
            )

    def test_central_task_toolbox_composes_local_and_mcp_tools_in_call_order(self):
        harness = make_composite_harness()
        client = policy_bound_client()
        remote = MCPTaskToolboxSession(
            harness,
            provider_id="provider",
            client=client,
            tool_definitions=({
                "alias": "mcp.provider.read_profile",
                "remote_name": "read_profile",
                "definition": schema("mcp.provider.read_profile"),
            },),
        )
        local_calls = []
        local = TaskToolboxSession(
            harness,
            ToolboxRegistry([ToolboxEntry("echo", lambda raw: local_calls.append(raw) or "local-ok")]),
            trusted_policy=LocalPolicy(),
            mcp_sessions=(remote,),
        )
        self.assertEqual(
            local.available_tool_names,
            ("echo", "mcp.provider.read_profile"),
        )
        definitions = local.filter_tool_definitions([
            {"type": "function", "function": {"name": "echo", "parameters": {"type": "object"}}}
        ])
        self.assertEqual(
            {item["function"]["name"] for item in definitions},
            {"echo", "mcp.provider.read_profile"},
        )
        envelope = json.dumps({"tool_calls": [
            {"id": "local", "name": "echo", "arguments": {"v": 1}},
            {"id": "remote", "name": "mcp.provider.read_profile", "arguments": {"profile_id": "p1"}},
        ]})
        results = local.protocol.dispatch(envelope)
        self.assertEqual([item.name for item in results], ["echo", "mcp.provider.read_profile"])
        self.assertEqual(len(local_calls), 1)
        self.assertEqual(client.test_calls[0][0], "tools/call")
        self.assertEqual(local.protocol.format_results(results).count("untrusted_tool_output"), 2)

    def test_rejects_arbitrary_client_without_runtime_policy_and_audit_contract(self):
        class FakeClient:
            allowed_tools = ("read_profile",)
            def call_tool(self, _name, _arguments):
                return {"ok": True}

        with self.assertRaisesRegex(TypeError, "exact MCPHTTPClient type"):
            MCPTaskToolboxSession(
                make_harness(), provider_id="provider", client=FakeClient(),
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


    def test_composite_toolbox_runs_through_agent_execution_loop(self):
        harness = make_composite_harness()
        client = policy_bound_client()
        remote = MCPTaskToolboxSession(
            harness,
            provider_id="provider",
            client=client,
            tool_definitions=({
                "alias": "mcp.provider.read_profile",
                "remote_name": "read_profile",
                "definition": schema("mcp.provider.read_profile"),
            },),
        )
        local_calls = []
        toolbox = TaskToolboxSession(
            harness,
            ToolboxRegistry([ToolboxEntry("echo", lambda raw: local_calls.append(raw) or "local-ok")]),
            trusted_policy=LocalPolicy(),
            mcp_sessions=(remote,),
        )
        responses = iter((
            {"text": "", "tool_calls": {"tool_calls": [
                {"id": "local", "name": "echo", "arguments": {"v": 1}},
                {"id": "remote", "name": "mcp.provider.read_profile", "arguments": {"profile_id": "p1"}},
            ]}},
            {"text": "delegated tools completed", "tool_calls": {"tool_calls": []}},
        ))
        loop = AgentExecutionLoop(
            lambda **_kwargs: next(responses),
            toolbox.protocol,
            harness=harness,
        )
        result = loop.run(
            "Read profile and echo a value.",
            tools=toolbox.filter_tool_definitions([
                {"type": "function", "function": {"name": "echo", "parameters": {"type": "object"}}}
            ]),
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.text, "delegated tools completed")
        self.assertEqual(result.tool_calls, 2)
        self.assertEqual(len(local_calls), 1)
        self.assertEqual(client.test_calls[0][0], "tools/call")


    def test_live_invocation_fence_is_checked_before_each_remote_call(self):
        checks = iter((True, False))
        session = MCPTaskToolboxSession(
            make_harness(), provider_id="provider", client=self.client,
            tool_definitions=({
                "alias": "mcp.provider.read_profile",
                "remote_name": "read_profile",
                "definition": schema("mcp.provider.read_profile"),
            },),
            invocation_guard=lambda: next(checks),
        )
        envelope = json.dumps({"tool_calls": [
            {"id": "first", "name": "mcp.provider.read_profile", "arguments": {"profile_id": "1"}},
            {"id": "second", "name": "mcp.provider.read_profile", "arguments": {"profile_id": "2"}},
        ]})
        with self.assertRaisesRegex(MCPTaskToolboxError, "task_invocation_fenced"):
            session.dispatch(envelope)
        self.assertEqual(len(self.client.test_calls), 1)

    def test_invocation_guard_exception_fails_closed_before_remote_call(self):
        def unavailable():
            raise OSError("lease store unavailable")
        session = MCPTaskToolboxSession(
            make_harness(), provider_id="provider", client=self.client,
            tool_definitions=({
                "alias": "mcp.provider.read_profile",
                "remote_name": "read_profile",
                "definition": schema("mcp.provider.read_profile"),
            },),
            invocation_guard=unavailable,
        )
        envelope = json.dumps({"tool_calls": [{
            "id": "first", "name": "mcp.provider.read_profile",
            "arguments": {"profile_id": "1"},
        }]})
        with self.assertRaisesRegex(MCPTaskToolboxError, "task_invocation_fenced"):
            session.dispatch(envelope)
        self.assertEqual(self.client.test_calls, [])


if __name__ == "__main__":
    unittest.main()
