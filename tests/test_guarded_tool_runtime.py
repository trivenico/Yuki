"""Tests for guarded CLI tool dispatch."""
import unittest

from core.guarded_tool_runtime import GuardedToolRuntime


class Policy:
    def __init__(self, allowed=True):
        self.allowed = allowed

    def authorize_tool(self, name):
        return self.allowed


class GuardedToolRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.events = []
        self.runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or argument},
            Policy(),
            audit=lambda action, outcome: self.events.append((action, outcome)),
            max_argument_chars=10,
            max_result_chars=5,
        )

    def test_registered_tool_runs_and_audits_metadata(self):
        self.assertEqual(self.runtime.invoke("echo", "hello"), "hello")
        self.assertEqual(self.calls, ["hello"])
        self.assertEqual(self.events[-1], ("tool:echo", "completed"))

    def test_context_is_passed_only_to_context_aware_handlers(self):
        from core.tool_execution_context import ToolExecutionContext

        class ContextHandler:
            def __init__(self):
                self.contexts = []
                self.legacy_calls = []
            def __call__(self, argument):
                self.legacy_calls.append(argument)
                return "legacy path must never run"
            def invoke_with_context(self, argument, context):
                self.contexts.append((argument, context))
                return "authorized-context"

        handler = ContextHandler()
        runtime = GuardedToolRuntime({"protected": handler}, Policy(), context_required_tools={"protected"})
        context = ToolExecutionContext("actor", "session-secret", "request")
        self.assertIn("context", runtime.invoke("protected", "{}").lower())
        self.assertEqual(handler.contexts, [])
        self.assertEqual(handler.legacy_calls, [])
        self.assertEqual(runtime.invoke("protected", "{}", execution_context=context),
                         "authorized-context")
        self.assertEqual(handler.contexts, [("{}", context)])
        self.assertEqual(handler.legacy_calls, [])

    def test_context_does_not_break_explicitly_unprotected_legacy_handlers(self):
        from core.tool_execution_context import ToolExecutionContext

        calls = []
        runtime = GuardedToolRuntime(
            {"plain": lambda value: calls.append(value) or "ran"}, Policy()
        )
        context = ToolExecutionContext("actor", "session-secret", "request")
        self.assertEqual(runtime.invoke("plain", "{}", execution_context=context), "ran")
        self.assertEqual(calls, ["{}"])

    def test_explicit_classification_must_cover_every_registered_tool(self):
        with self.assertRaisesRegex(ValueError, "every registered tool"):
            GuardedToolRuntime(
                {"protected": lambda _: "p", "legacy": lambda _: "l"},
                Policy(),
                context_required_tools=set(),
                legacy_tools={"legacy"},
            )

    def test_context_required_handler_must_implement_context_dispatch(self):
        with self.assertRaisesRegex(TypeError, "invoke_with_context"):
            GuardedToolRuntime(
                {"protected": lambda _: "unsafe"},
                Policy(),
                context_required_tools={"protected"},
            )


    def test_protected_tool_arguments_cannot_override_trusted_identity(self):
        from core.tool_execution_context import ToolExecutionContext

        class ContextHandler:
            def __init__(self):
                self.calls = []
            def __call__(self, argument):
                raise AssertionError("legacy dispatch must not run")
            def invoke_with_context(self, argument, context):
                self.calls.append(argument)
                return "read"

        handler = ContextHandler()
        runtime = GuardedToolRuntime(
            {"protected": handler}, Policy(), context_required_tools={"protected"},
        )
        context = ToolExecutionContext("actor", "session-secret", "request")
        for argument in (
            '{"workspace_id":"attacker-workspace"}',
            '{"nested":{"session_token":"attacker-token"}}',
            '["not","an","object"]',
        ):
            with self.subTest(argument=argument):
                self.assertIn("cannot select identity", runtime.invoke(
                    "protected", argument, execution_context=context,
                ))
        self.assertEqual(handler.calls, [])

    def test_session_bound_handler_rechecks_authorization_version_after_read(self):
        from types import SimpleNamespace
        from core.guarded_tool_runtime import SessionBoundToolHandler
        from core.tool_execution_context import ToolExecutionContext

        class Auth:
            def __init__(self):
                self.calls = 0
            def resolve_session(self, token):
                self.calls += 1
                version = 1 if self.calls == 1 else 2
                return SimpleNamespace(user_id="actor", authorization_version=version)

        auth = Auth()
        handler = SessionBoundToolHandler(auth, lambda argument, principal: "private content")
        context = ToolExecutionContext("actor", "session-secret", "request")
        self.assertEqual(handler.invoke_with_context("{}", context),
                         "Protected data access denied.")
        self.assertEqual(auth.calls, 2)

    def test_session_bound_handler_denies_missing_or_mismatched_principal(self):
        from types import SimpleNamespace
        from core.guarded_tool_runtime import SessionBoundToolHandler
        from core.tool_execution_context import ToolExecutionContext

        class Auth:
            def resolve_session(self, token):
                return SimpleNamespace(user_id="different-actor", authorization_version=1)

        handler = SessionBoundToolHandler(Auth(), lambda *_: "must not read")
        context = ToolExecutionContext("actor", "session-secret", "request")
        self.assertEqual(handler.invoke_with_context("{}", context),
                         "Protected data access denied.")

    def test_denied_tool_does_not_execute(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or argument},
            Policy(False),
        )
        self.assertIn("blocked", runtime.invoke("echo", "hello"))
        self.assertEqual(self.calls, [])

    def test_unknown_and_oversized_arguments_fail_closed(self):
        self.assertEqual(self.runtime.invoke("missing"), "Unknown tool.")
        self.assertIn("too long", self.runtime.invoke("echo", "x" * 11))
        self.assertEqual(self.calls, [])

    def test_result_is_bounded(self):
        self.assertEqual(self.runtime.invoke("echo", "123456789"), "12345… [truncated]")

    def test_tool_exception_does_not_leak_exception(self):
        runtime = GuardedToolRuntime({"bad": lambda _: 1 / 0}, Policy())
        self.assertEqual(runtime.invoke("bad"), "The tool failed. Check the input and try again.")

    def test_policy_exception_denies_execution(self):
        class BrokenPolicy:
            def authorize_tool(self, name):
                raise RuntimeError("policy failure")
        runtime = GuardedToolRuntime({"echo": lambda _: self.calls.append("ran")}, BrokenPolicy())
        self.assertIn("blocked", runtime.invoke("echo"))
        self.assertEqual(self.calls, [])

    def test_rejects_non_dictionary_registry_and_non_callable_handlers(self):
        with self.assertRaises(TypeError):
            GuardedToolRuntime([], Policy())
        with self.assertRaises(TypeError):
            GuardedToolRuntime({"echo": "not callable"}, Policy())

    def test_rejects_invalid_names_and_policy_contract(self):
        for name in ("", "x" * 129, 123):
            with self.subTest(name=name), self.assertRaises((TypeError, ValueError)):
                GuardedToolRuntime({name: lambda _: "ok"}, Policy())
        with self.assertRaises(TypeError):
            GuardedToolRuntime({"echo": lambda _: "ok"}, object())

    def test_rejects_invalid_limits(self):
        for value in (0, -1, True, 1.5, "5", 1_000_001):
            with self.subTest(argument_limit=value), self.assertRaises(ValueError):
                GuardedToolRuntime({"echo": lambda _: "ok"}, Policy(), max_argument_chars=value)
            with self.subTest(result_limit=value), self.assertRaises(ValueError):
                GuardedToolRuntime({"echo": lambda _: "ok"}, Policy(), max_result_chars=value)

    def test_audit_failure_does_not_change_authorization_or_result(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: argument},
            Policy(),
            audit=lambda *_: (_ for _ in ()).throw(OSError("audit unavailable")),
        )
        self.assertEqual(runtime.invoke("echo", "ok"), "ok")


if __name__ == "__main__":
    unittest.main()
