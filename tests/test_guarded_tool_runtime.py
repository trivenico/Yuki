"""Tests for guarded CLI tool dispatch."""
import unittest

from core.guarded_tool_runtime import GuardedToolRuntime


class Policy:
    def __init__(self, allowed=True):
        self.allowed = allowed

    def authorize_tool(self, name):
        return self.allowed


class GuardedToolRuntimeTests(unittest.TestCase):
    def test_context_bound_handler_runs_only_through_protected_dispatch(self):
        from core.context_bound_tool import ContextBoundToolHandler
        from core.tool_execution_context import ToolExecutionContext

        events = []
        handler = ContextBoundToolHandler(
            authorize=lambda context, arguments: (
                events.append(("authorize", context.actor_id, arguments["resource"])) or True
            ),
            execute=lambda context, arguments: (
                events.append(("execute", context.actor_id, arguments["resource"])) or "read-only-result"
            ),
        )
        runtime = GuardedToolRuntime(
            {"knowledge.search": handler},
            Policy(),
            context_required_tools={"knowledge.search"},
        )
        self.assertIn("context", runtime.invoke("knowledge.search", '{"resource":"doc-1"}'))
        self.assertEqual(events, [])
        context = ToolExecutionContext("owner-1", "session-secret", "request-1")
        self.assertEqual(
            runtime.invoke("knowledge.search", '{"resource":"doc-1"}',
                           execution_context=context),
            "read-only-result",
        )
        self.assertEqual(events, [
            ("authorize", "owner-1", "doc-1"),
            ("execute", "owner-1", "doc-1"),
        ])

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

    def test_policy_must_return_literal_true_to_authorize(self):
        for decision in (1, "true", ["allow"], object(), None, False):
            with self.subTest(decision=type(decision).__name__):
                calls = []
                class NonBooleanPolicy:
                    def authorize_tool(self, name):
                        return decision
                runtime = GuardedToolRuntime(
                    {"echo": lambda _: calls.append("ran") or "result"},
                    NonBooleanPolicy(),
                )
                self.assertIn("blocked", runtime.invoke("echo"))
                self.assertEqual(calls, [])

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
