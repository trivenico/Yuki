import unittest

from core.action_gateway import AuthenticatedActionGateway
from core.structured_tool_protocol import StructuredToolProtocol
from core.tool_execution_context import ToolExecutionContext


class _Handler:
    def __init__(self):
        self.calls = []

    def invoke_with_context(self, argument, context):
        self.calls.append((argument, context.actor_id, context.request_id))
        return "ok"


class AuthenticatedActionGatewayTests(unittest.TestCase):
    def setUp(self):
        self.handler = _Handler()
        self.events = []
        self.context = ToolExecutionContext(
            actor_id="owner-1", session_token="secret-session", request_id="request-1",
        )
        self.gateway = AuthenticatedActionGateway(
            {"workspace.read": self.handler},
            authorize=lambda context, name: context.actor_id == "owner-1" and name == "workspace.read",
            audit=self.events.append,
        )
        self.protocol = StructuredToolProtocol(self.gateway)

    def test_factory_returns_request_scoped_structured_protocol(self):
        from core.action_gateway import build_authenticated_action_protocol
        protocol = build_authenticated_action_protocol(
            {"workspace.read": self.handler},
            authorize=lambda context, _name: context.actor_id == "owner-1",
            audit=self.events.append,
        )
        self.assertIsInstance(protocol, StructuredToolProtocol)
        self.assertEqual(protocol.registered_tool_names, frozenset({"workspace.read"}))

    def test_is_compatible_with_structured_tool_protocol(self):
        result = self.protocol.dispatch(
            '{"tool_calls":[{"id":"call1","name":"workspace.read","arguments":{"path":"notes.txt"}}]}',
            execution_context=self.context,
        )
        self.assertEqual(result[0].output, "ok")
        self.assertEqual(self.handler.calls, [('{"path":"notes.txt"}', "owner-1", "request-1")])
        self.assertEqual([event["phase"] for event in self.events], ["before", "after"])
        self.assertNotIn("secret-session", repr(self.events))

    def test_missing_context_denies_without_handler_invocation(self):
        result = self.gateway.invoke("workspace.read", "{}")
        self.assertIn("trusted authenticated execution context", result)
        self.assertEqual(self.handler.calls, [])
        self.assertEqual(self.events, [])

    def test_actor_policy_denies_without_audit_or_handler(self):
        gateway = AuthenticatedActionGateway(
            {"workspace.read": self.handler},
            authorize=lambda _context, _name: False,
            audit=self.events.append,
        )
        result = gateway.invoke("workspace.read", "{}", execution_context=self.context)
        self.assertIn("denied", result)
        self.assertEqual(self.handler.calls, [])
        self.assertEqual(self.events, [])

    def test_pre_execution_audit_failure_denies_action(self):
        def broken_audit(_event):
            raise OSError("audit store unavailable")
        gateway = AuthenticatedActionGateway(
            {"workspace.read": self.handler},
            authorize=lambda _context, _name: True,
            audit=broken_audit,
        )
        result = gateway.invoke("workspace.read", "{}", execution_context=self.context)
        self.assertIn("audit is unavailable", result)
        self.assertEqual(self.handler.calls, [])

    def test_legacy_handler_is_rejected_at_composition(self):
        with self.assertRaisesRegex(TypeError, "must_accept_context"):
            AuthenticatedActionGateway(
                {"unsafe": lambda _argument: "called"},
                authorize=lambda _context, _name: True,
                audit=self.events.append,
            )

    def test_audit_finalization_failure_is_reported_without_claiming_rollback(self):
        count = {"value": 0}
        def audit(_event):
            count["value"] += 1
            if count["value"] == 2:
                raise OSError("audit unavailable")
        gateway = AuthenticatedActionGateway(
            {"workspace.read": self.handler},
            authorize=lambda _context, _name: True,
            audit=audit,
        )
        result = gateway.invoke("workspace.read", "{}", execution_context=self.context)
        self.assertIn("operator review is required", result)
        self.assertEqual(len(self.handler.calls), 1)


if __name__ == "__main__":
    unittest.main()
